"""
MONTA — Master Orchestration Graph
=====================================
The main LangGraph that coordinates the entire editing pipeline.

Flow:
    Prompt → Context → Director (plans + executes Intelligence → Story) → Style →
    Timeline → Audio → Execute → Critic → (retry story?) → Render

Layers 3–7 delegate to ``MontaPipeline``; Layers 8–13 wire into the real
Style Engine, Timeline Generator, Audio Studio, Edit Executor, Critic System,
and Render Farm services. Each node reads and writes JSON-mode contract dicts
so the state is checkpointable.
"""

from pathlib import Path
import tempfile
from typing import Any, Optional

from langgraph.graph import StateGraph, END

from orchestration.agents.critic.evaluator import CriticEvaluator
from orchestration.agents.critic.retry_logic import RetryManager
from orchestration.agents.story import StoryDesignError
from orchestration.pipeline import MontaPipeline
from orchestration.state.graph_state import MontaState
from services.audio_studio.studio import AudioStudio
from services.edit_executor.compiler import FFmpegCompiler
from services.edit_executor.validator import EditPlanValidator
from services.render_farm.renderer import MediaRenderer
from services.style_engine.mapper import StyleMapper
from services.timeline_generator.translator import StoryToTimelineTranslator
from shared.constants import CRITIC_RETRY_THRESHOLD, MAX_CRITIC_RETRIES
from shared.contracts.clip import ClipSource
from shared.contracts.context import ContextPack
from shared.contracts.evaluation import StoryAttempt, StoryJudgement
from shared.contracts.intent import IntentAnalysis
from shared.contracts.story import StoryPlan
from shared.contracts.timeline import TimelineIR
from shared.exceptions import PipelineError
from shared.observability import catalog as m


def _extract_intent_value(intent: Any, key: str, default: Optional[str] = None) -> Optional[str]:
    """Extract a scalar value from either a flat intent dict or an IntentAnalysis JSON dict."""
    if not intent:
        return default
    raw = intent.get(key) if isinstance(intent, dict) else getattr(intent, key, None)
    if raw is None:
        return default
    if isinstance(raw, dict) and "value" in raw:
        val = raw["value"]
        return str(val) if val is not None else default
    if hasattr(raw, "value"):
        val = raw.value
        return str(val.value if hasattr(val, "value") else val) if val is not None else default
    return str(raw)


def story_projection(plan: StoryPlan) -> dict:
    """Act and story-timeline views consumed by Layers 8–9 and the timelines table.

    Layer 7 writes ``story_timeline``; Layer 9 owns ``timeline`` (the final edit
    sequence) and must derive it from ``story_timeline``/``story_plan``.
    """
    return {
        "story_acts": [
            {"act_number": i + 1, "act_id": a.act_id, "theme": a.name, "clips": list(a.clip_ids), "mood": plan.emotion.value.value}
            for i, a in enumerate(plan.reasoning.acts)
        ],
        "story_timeline": [
            {"clip_id": s.clip_id, "start": s.start, "end": s.end, "source_in": s.source_in, "source_out": s.source_out,
             "act": s.act_id, "is_hero": s.is_hero, "energy": s.energy, "transition": "cut"}
            for s in plan.timeline
        ],
    }


def build_master_graph(pipeline: MontaPipeline) -> StateGraph:
    """
    Build the master orchestration graph.

    This graph coordinates all 14 layers of the MONTA pipeline.
    """

    async def parse_prompt_node(state: MontaState) -> dict:
        """Layer 3: free-form prompt → IntentAnalysis."""
        intent = await pipeline.interpret(state.get("raw_prompt", ""))
        return {"intent": intent.model_dump(mode="json")}

    async def compose_context_node(state: MontaState) -> dict:
        """Layer 4: probe clips and assemble the ContextPack."""
        sources = [ClipSource(**c) for c in state.get("clips", [])]
        if not sources:
            raise PipelineError("no clips in state")
        metas, failures = await pipeline.probe(sources)
        if not metas:
            raise PipelineError("no clip could be read: " + "; ".join(f"{f.clip_id}: {f.reason}" for f in failures))
        pack = await pipeline.compose(
            project_id=state["project_id"], user_id=state["user_id"],
            intent=IntentAnalysis.model_validate(state["intent"]), metadata=metas,
        )
        return {"context_pack": pack.model_dump(mode="json"),
                "probe_failures": [{"clip_id": f.clip_id, "reason": f.reason} for f in failures]}

    async def director_node(state: MontaState) -> dict:
        """Layers 5–7: Director plans the task graph and runs Video Intelligence → Story Architect."""
        pack = ContextPack.model_validate(state["context_pack"])
        plan, report, ctx = await pipeline.execute(pack)
        story = ctx.results.get("design_story")
        validation = ctx.results.get("validate_story")
        out = {
            "execution_plan": plan.model_dump(mode="json"),
            "execution_report": report.model_dump(mode="json"),
            "context_pack": ctx.pack.model_dump(mode="json"),
            "intent": ctx.pack.intent.model_dump(mode="json"),
            "story_plan": story.model_dump(mode="json") if story else None,
            "story_validation": validation.model_dump(mode="json") if validation else None,
            "story_valid": bool(validation and validation.passed),
            "rejected_patterns": [],
        }
        if story is None:
            out["error"] = f"story design failed: {report.reasoning}"
            return out
        judgement = await pipeline.judge_story(story, ctx.pack)
        attempt = StoryAttempt(attempt=0, story_pattern=story.story_pattern, judgement=judgement, kept=True,
                               reason="initial story")
        return out | {
            "story_judgement": judgement.model_dump(mode="json"),
            "story_attempts": [attempt.model_dump(mode="json")],
        } | story_projection(story)

    async def build_story_node(state: MontaState) -> dict:
        """Layer 7 (Critic retry): try an alternative story; keep whichever the independent judge ranks higher.

        The best plan seen so far is never replaced by a worse one, so retries can only
        improve (or preserve) the final story.
        """
        pack = ContextPack.model_validate(state["context_pack"])
        attempts = list(state.get("story_attempts", []))
        rejected = list(dict.fromkeys(state.get("rejected_patterns", []) + [a["story_pattern"] for a in attempts]))
        retry_count = state.get("retry_count", 0) + 1
        try:
            candidate, validation = await pipeline.redesign_story(pack, avoid_patterns=rejected)
        except StoryDesignError as e:
            note = StoryAttempt(attempt=retry_count, story_pattern="none", kept=False, reason=f"no alternative story: {e}",
                                judgement=StoryJudgement.model_validate(state["story_judgement"]))
            return {"retry_count": retry_count, "story_attempts": attempts + [note.model_dump(mode="json")]}
        judgement = await pipeline.judge_story(candidate, pack)
        best = StoryJudgement.model_validate(state["story_judgement"]) if state.get("story_judgement") else None
        improved = best is None or judgement.rank_key > best.rank_key
        reason = (f"judge {judgement.overall_score:.2f} (valid={judgement.valid_plan}) vs best "
                  f"{best.overall_score:.2f} (valid={best.valid_plan})" if best else "no previous story")
        attempt = StoryAttempt(attempt=retry_count, story_pattern=candidate.story_pattern, judgement=judgement,
                               kept=improved, reason=("replaced best: " if improved else "kept previous best: ") + reason)
        m.STORY_RETRY.inc(result="replaced" if improved else "kept_best")
        out = {
            "rejected_patterns": rejected + [candidate.story_pattern],
            "retry_count": retry_count,
            "story_attempts": attempts + [attempt.model_dump(mode="json")],
        }
        if not improved:
            return out
        return out | {
            "story_plan": candidate.model_dump(mode="json"),
            "story_validation": validation.model_dump(mode="json"),
            "story_valid": validation.passed,
            "story_judgement": judgement.model_dump(mode="json"),
        } | story_projection(candidate)

    graph = StateGraph(MontaState)

    # Layer 3: Prompt Intelligence
    graph.add_node("parse_prompt", parse_prompt_node)
    # Layer 4: Context Composer
    graph.add_node("compose_context", compose_context_node)
    # Layers 5-7: Director executes Video Intelligence and Story Architect
    graph.add_node("director", director_node)
    # Layer 7: Story Architect (critic retry path)
    graph.add_node("build_story", build_story_node)
    # Layer 8: Style Engine
    graph.add_node("apply_style", apply_style_node)
    # Layer 9: Timeline Generator
    graph.add_node("generate_timeline", generate_timeline_node)
    # Layer 10: Audio Studio
    graph.add_node("process_audio", process_audio_node)
    # Layer 11: Edit Executor
    graph.add_node("execute_edits", execute_edits_node)
    # Layer 12: Critic System
    graph.add_node("evaluate", evaluate_node)
    # Layer 13: Render Farm
    graph.add_node("render", render_node)

    graph.set_entry_point("parse_prompt")
    graph.add_edge("parse_prompt", "compose_context")
    graph.add_edge("compose_context", "director")
    graph.add_conditional_edges("director", story_ready, {"continue": "apply_style", "stop": END})
    graph.add_edge("build_story", "apply_style")
    graph.add_edge("apply_style", "generate_timeline")
    graph.add_edge("generate_timeline", "process_audio")
    graph.add_edge("process_audio", "execute_edits")
    graph.add_edge("execute_edits", "evaluate")

    # Critic → conditional: retry story or render
    graph.add_conditional_edges(
        "evaluate",
        should_retry,
        {
            "retry": "build_story",
            "render": "render",
        }
    )

    graph.add_edge("render", END)

    return graph


def story_ready(state: MontaState) -> str:
    """Stop the graph when Layers 5–7 could not produce a story."""
    return "continue" if state.get("story_plan") else "stop"


# --- Layers 8-13 node implementations ---

async def apply_style_node(state: MontaState) -> dict:
    """Layer 8: Style Engine maps style parameters from ContextPack or prompt."""
    style_override = state.get("style_config") or None
    if state.get("context_pack"):
        pack = ContextPack.model_validate(state["context_pack"])
        resolved = StyleMapper.resolve_style_for_pack(pack, style_override=style_override)
    else:
        mapper = StyleMapper()
        resolved = await mapper.map_style(
            state.get("raw_prompt", ""),
            intent=state.get("intent"),
        )
        if style_override:
            resolved.update(style_override)
    return {"style_config": resolved}


async def generate_timeline_node(state: MontaState) -> dict:
    """Layer 9: Timeline Generator produces TimelineIR and edit sequence."""
    if not state.get("story_plan") or not state.get("context_pack"):
        return {"timeline": list(state.get("story_timeline") or []), "timeline_ir": None}

    story = StoryPlan.model_validate(state["story_plan"])
    pack = ContextPack.model_validate(state["context_pack"])
    style_override = state.get("style_config") or None

    timeline_ir = StoryToTimelineTranslator.translate(
        story,
        pack,
        style_override=style_override,
    )

    energy_by_idx = {cut.index: cut.energy for cut in story.timeline}
    timeline_entries = []
    for idx, seg in enumerate(timeline_ir.video_segments):
        timeline_entries.append({
            "segment_id": seg.segment_id,
            "clip_id": seg.clip_id,
            "source_path": seg.source_path,
            "start": round(seg.timeline_start_ms / 1000.0, 3),
            "end": round(seg.timeline_end_ms / 1000.0, 3),
            "timeline_start_ms": seg.timeline_start_ms,
            "timeline_end_ms": seg.timeline_end_ms,
            "source_in_ms": seg.source_in_ms,
            "source_out_ms": seg.source_out_ms,
            "act": seg.act_id,
            "is_hero": seg.is_hero,
            "energy": energy_by_idx.get(idx, 5.0),
            "transition": seg.transition_in.value,
            "transition_ms": seg.transition_in_ms,
            "color": seg.color.model_dump(mode="json") if seg.color else None,
        })

    return {
        "timeline": timeline_entries,
        "timeline_ir": timeline_ir.model_dump(mode="json"),
    }


async def process_audio_node(state: MontaState) -> dict:
    """Layer 10: Audio Studio generates/processes soundtrack and attaches audio tracks."""
    style_cfg = state.get("style_config") or {}
    music_style = str(style_cfg.get("music", "cinematic"))

    if not state.get("timeline_ir"):
        return {
            "audio_config": {
                "style": music_style,
                "tracks": [],
                "has_foreground_audio": False,
            }
        }

    timeline_ir = TimelineIR.model_validate(state["timeline_ir"])
    studio = AudioStudio()
    audio_segments = await studio.create_soundtrack(timeline_ir, style=music_style)
    from shared.contracts.base import revalidate
    updated_ir = revalidate(timeline_ir, audio_segments=audio_segments)
    has_fg = any(seg.has_audio for seg in timeline_ir.video_segments)

    return {
        "audio_config": {
            "style": music_style,
            "tracks": [seg.model_dump(mode="json") for seg in audio_segments],
            "has_foreground_audio": has_fg,
        },
        "timeline_ir": updated_ir.model_dump(mode="json"),
        "has_dialogue": bool(state.get("has_dialogue", has_fg)),
    }


async def execute_edits_node(state: MontaState) -> dict:
    """Layer 11: Edit Executor validates TimelineIR and compiles deterministic FFmpeg plan."""
    if not state.get("timeline_ir"):
        return {
            "edit_result": {
                "valid": False,
                "errors": [{"code": "missing_timeline", "message": "No timeline_ir in state"}],
                "warnings": [],
            }
        }

    timeline_ir = TimelineIR.model_validate(state["timeline_ir"])
    validator = EditPlanValidator()
    validation = validator.validate(timeline_ir)

    output_path = state.get("output_path") or str(
        Path(tempfile.gettempdir()) / "monta_renders" / f"{timeline_ir.project_id}.mp4"
    )
    compiler = FFmpegCompiler()
    cmd = compiler.compile(timeline_ir, output_path=output_path)

    return {
        "edit_result": {
            "valid": validation.is_valid,
            "errors": [
                {
                    "code": err.code.value,
                    "message": err.message,
                    "segment_id": err.segment_id,
                    "clip_id": err.clip_id,
                }
                for err in validation.errors
            ],
            "warnings": list(validation.warnings),
            "output_path": cmd.output_path,
            "argv": list(cmd.argv),
            "input_files": list(cmd.input_files),
            "expected_duration_s": cmd.expected_duration_s,
            "filter_graph": cmd.filter_graph,
            "encoder_used": cmd.encoder_used,
        }
    }


async def evaluate_node(state: MontaState) -> dict:
    """Layer 12: Critic System evaluates edit quality across all five dimensions."""
    evaluator = CriticEvaluator()
    retry_manager = RetryManager()

    timeline = state.get("timeline") or state.get("story_timeline") or []
    audio_cfg = state.get("audio_config") or {}
    audio_tracks = audio_cfg.get("tracks", []) if isinstance(audio_cfg, dict) else []
    captions = state.get("captions") or []
    intent = state.get("intent") or {}
    style_cfg = state.get("style_config") or {}

    pace = _extract_intent_value(intent, "pace", default="medium") or "medium"
    color_grade = (
        (style_cfg.get("color_grade") if isinstance(style_cfg, dict) else None)
        or _extract_intent_value(intent, "color_grade")
        or _extract_intent_value(intent, "color")
    )
    has_dialogue = bool(
        state.get(
            "has_dialogue",
            audio_cfg.get("has_foreground_audio", False) if isinstance(audio_cfg, dict) else False,
        )
    )

    result = await evaluator.evaluate({
        "timeline": timeline,
        "audio_segments": audio_tracks,
        "captions": captions,
        "has_dialogue": has_dialogue,
        "pace": pace,
        "color_grade": color_grade,
        "requested_captions": bool(captions),
        "story_plan": state.get("story_plan"),
    })

    scores = result["scores"]
    overall = result["overall_score"]
    retry_count = state.get("retry_count", 0)
    will_retry = retry_manager.should_retry(overall, retry_count, threshold=CRITIC_RETRY_THRESHOLD)
    strategy = retry_manager.get_retry_strategy(result["feedback"], scores, threshold=CRITIC_RETRY_THRESHOLD)

    return {
        "critic_score": overall,
        "critic_feedback": {
            "scores": scores,
            "feedback": result["feedback"],
            "retry_strategy": strategy,
        },
        "should_retry": will_retry,
        "story_score": scores["story_quality"],
        "pacing_score": scores["pacing"],
        "music_sync_score": scores["music_sync"],
        "caption_score": scores["caption_timing"],
        "visual_score": scores["visual_consistency"],
    }


async def render_node(state: MontaState) -> dict:
    """Layer 13: Render Farm generates final output via MediaRenderer."""
    if not state.get("timeline_ir"):
        return {
            "render_output": {
                "success": False,
                "skipped": True,
                "errors": ["No timeline_ir available to render"],
            }
        }

    timeline_ir = TimelineIR.model_validate(state["timeline_ir"])
    edit_result = state.get("edit_result") or {}
    output_path = (
        edit_result.get("output_path")
        or state.get("output_path")
        or str(Path(tempfile.gettempdir()) / "monta_renders" / f"{timeline_ir.project_id}.mp4")
    )

    # If pre-execution validation failed (e.g. synthetic/missing source media),
    # report cleanly rather than failing with an unhandled subprocess error.
    if edit_result and edit_result.get("valid") is False:
        return {
            "render_output": {
                "success": False,
                "skipped": True,
                "output_path": output_path,
                "errors": edit_result.get("errors", []),
            }
        }

    renderer = MediaRenderer()
    result = await renderer.render(timeline_ir, output_path=output_path)
    return {
        "render_output": {
            "success": result.success,
            "skipped": False,
            "output_path": result.output_path,
            "duration_s": result.duration_s,
            "file_size_bytes": result.file_size_bytes,
            "width": result.width,
            "height": result.height,
            "fps": result.fps,
            "video_codec": result.video_codec,
            "audio_codec": result.audio_codec,
            "encoder_used": result.encoder_used,
            "render_time_s": result.render_time_s,
            "validation_passed": result.validation_passed,
            "warnings": list(result.warnings),
            "errors": [result.error_message] if result.error_message else [],
            "execution_plan": result.execution_plan,
        }
    }


def should_retry(state: MontaState) -> str:
    """Decide whether to retry the story or proceed to render."""
    score = state.get("critic_score", 0.0)
    retries = state.get("retry_count", 0)
    retry_manager = RetryManager()
    if retry_manager.should_retry(score, retries, threshold=CRITIC_RETRY_THRESHOLD) and retries < MAX_CRITIC_RETRIES:
        return "retry"
    return "render"
