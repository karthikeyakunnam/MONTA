"""
MONTA — Shared Pipeline Stage Core (Layers 8–13)
=================================================
Single authoritative stage implementations shared by ``orchestration/graphs/master_graph.py``
and ``workers/tasks/pipeline_tasks.py``.

Each stage helper wraps the real underlying MONTA service:
    * Layer 8  — ``run_style_stage``        → ``StyleMapper``
    * Layer 9  — ``run_timeline_stage``     → ``StoryToTimelineTranslator``
    * Layer 10 — ``run_audio_stage``        → ``AudioStudio``
    * Layer 11 — ``run_edit_compile_stage`` → ``EditPlanValidator`` + ``FFmpegCompiler``
    * Layer 12 — ``run_critic_stage``       → ``CriticEvaluator`` + ``RetryManager``
    * Layer 13 — ``run_render_stage``       → ``MediaRenderer``

All contract updates go through ``shared.contracts.base.revalidate`` (never ``model_copy``).
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
import tempfile
from typing import Any, Optional

from orchestration.agents.critic.evaluator import CriticEvaluator
from orchestration.agents.critic.retry_logic import RetryManager
from services.audio_studio.studio import AudioStudio
from services.edit_executor.compiler import FFmpegCompiler
from services.edit_executor.validator import EditPlanValidator
from services.render_farm.renderer import MediaRenderer
from services.style_engine.mapper import StyleMapper
from services.timeline_generator.translator import StoryToTimelineTranslator
from shared.constants import CRITIC_RETRY_THRESHOLD
from shared.contracts.base import revalidate
from shared.contracts.context import ContextPack
from shared.contracts.story import StoryPlan
from shared.contracts.timeline import AudioSegmentIR, TimelineIR


def extract_intent_value(intent: Any, key: str, default: Optional[str] = None) -> Optional[str]:
    """Extract a scalar value from either a flat intent dict or an IntentAnalysis JSON dict/model."""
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


def _as_context_pack(pack: ContextPack | dict[str, Any]) -> ContextPack:
    return pack if isinstance(pack, ContextPack) else ContextPack.model_validate(pack)


def _as_story_plan(story: StoryPlan | dict[str, Any]) -> StoryPlan:
    return story if isinstance(story, StoryPlan) else StoryPlan.model_validate(story)


def _as_timeline_ir(timeline_ir: TimelineIR | dict[str, Any]) -> TimelineIR:
    return timeline_ir if isinstance(timeline_ir, TimelineIR) else TimelineIR.model_validate(timeline_ir)


def resolve_style_sync(
    context_pack: ContextPack | dict[str, Any],
    *,
    style_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Synchronous Layer 8 helper when a ContextPack is already available."""
    pack = _as_context_pack(context_pack)
    return StyleMapper.resolve_style_for_pack(pack, style_override=style_override or None)


async def run_style_stage(
    *,
    context_pack: ContextPack | dict[str, Any] | None = None,
    raw_prompt: str = "",
    intent: Any = None,
    style_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Layer 8: Style Engine maps style parameters from ContextPack or prompt."""
    override = style_override or None
    if context_pack is not None:
        return resolve_style_sync(context_pack, style_override=override)
    mapper = StyleMapper()
    resolved = await mapper.map_style(raw_prompt, intent=intent)
    if override:
        resolved.update(override)
    return resolved


def run_timeline_stage(
    *,
    story_plan: StoryPlan | dict[str, Any] | None,
    context_pack: ContextPack | dict[str, Any] | None,
    style_override: dict[str, Any] | None = None,
    audio_segments: Sequence[AudioSegmentIR] | None = None,
    segment_crops: dict[int, tuple[int, int, int, int]] | None = None,
    fallback_story_timeline: Sequence[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Layer 9: Timeline Generator produces TimelineIR and edit sequence entries."""
    if not story_plan or not context_pack:
        return {"timeline": list(fallback_story_timeline or []), "timeline_ir": None}

    story = _as_story_plan(story_plan)
    pack = _as_context_pack(context_pack)

    timeline_ir = StoryToTimelineTranslator.translate(
        story,
        pack,
        style_override=style_override or None,
        audio_segments=audio_segments,
        segment_crops=segment_crops,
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


async def run_audio_stage(
    *,
    timeline_ir: TimelineIR | dict[str, Any] | None,
    style_config: dict[str, Any] | None = None,
    style: str | None = None,
    has_dialogue: bool | None = None,
    enable_ducking: bool = True,
) -> dict[str, Any]:
    """Layer 10: Audio Studio generates/processes soundtrack and attaches audio tracks."""
    style_cfg = style_config or {}
    music_style = str(style or style_cfg.get("music", "cinematic"))

    if not timeline_ir:
        return {
            "audio_config": {
                "style": music_style,
                "tracks": [],
                "has_foreground_audio": False,
            }
        }

    ir = _as_timeline_ir(timeline_ir)
    studio = AudioStudio()
    audio_segments = await studio.create_soundtrack(
        ir,
        style=music_style,
        enable_ducking=enable_ducking,
    )
    updated_ir = revalidate(ir, audio_segments=audio_segments)
    has_fg = any(seg.has_audio for seg in ir.video_segments)

    return {
        "audio_config": {
            "style": music_style,
            "tracks": [seg.model_dump(mode="json") for seg in audio_segments],
            "has_foreground_audio": has_fg,
        },
        "timeline_ir": updated_ir.model_dump(mode="json"),
        "has_dialogue": bool(has_fg if has_dialogue is None else has_dialogue),
    }


def run_edit_compile_stage(
    *,
    timeline_ir: TimelineIR | dict[str, Any] | None,
    output_path: str | None = None,
    source_durations_ms: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Layer 11: Edit Executor validates TimelineIR and compiles deterministic FFmpeg plan."""
    if not timeline_ir:
        return {
            "edit_result": {
                "valid": False,
                "errors": [{"code": "missing_timeline", "message": "No timeline_ir in state"}],
                "warnings": [],
            }
        }

    ir = _as_timeline_ir(timeline_ir)
    validator = EditPlanValidator()
    validation = validator.validate(ir, source_durations_ms=source_durations_ms)

    resolved_output = output_path or str(
        Path(tempfile.gettempdir()) / "monta_renders" / f"{ir.project_id}.mp4"
    )
    compiler = FFmpegCompiler()
    cmd = compiler.compile(ir, output_path=resolved_output)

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


async def run_critic_stage(
    *,
    timeline: TimelineIR | Sequence[dict[str, Any]] | None = None,
    audio_tracks: Sequence[dict[str, Any]] | None = None,
    captions: Sequence[dict[str, Any]] | None = None,
    has_dialogue: bool | None = None,
    intent: Any = None,
    style_config: dict[str, Any] | None = None,
    story_plan: StoryPlan | dict[str, Any] | None = None,
    pace: str | None = None,
    color_grade: str | None = None,
    retry_count: int = 0,
    threshold: float = CRITIC_RETRY_THRESHOLD,
) -> dict[str, Any]:
    """Layer 12: Critic System evaluates edit quality across all five dimensions."""
    evaluator = CriticEvaluator()
    retry_manager = RetryManager()

    if isinstance(timeline, TimelineIR):
        timeline_entries = [
            {
                "index": i,
                "clip_id": seg.clip_id,
                "timeline_start_ms": seg.timeline_start_ms,
                "timeline_end_ms": seg.timeline_end_ms,
                "start": seg.timeline_start_ms / 1000.0,
                "end": seg.timeline_end_ms / 1000.0,
                "is_hero": seg.is_hero,
                "color": seg.color.model_dump(mode="json") if seg.color else None,
            }
            for i, seg in enumerate(timeline.video_segments)
        ]
        resolved_audio = (
            list(audio_tracks)
            if audio_tracks is not None
            else [
                {
                    "track_id": trk.track_id,
                    "volume": trk.volume,
                    "ducking": trk.ducking,
                    "loop": trk.loop,
                }
                for trk in timeline.audio_segments
            ]
        )
        resolved_dialogue = (
            any(seg.has_audio for seg in timeline.video_segments)
            if has_dialogue is None
            else bool(has_dialogue)
        )
    else:
        timeline_entries = list(timeline or [])
        resolved_audio = list(audio_tracks or [])
        resolved_dialogue = bool(has_dialogue)

    story_dict: dict[str, Any] | None
    story_pace: str | None = None
    if isinstance(story_plan, StoryPlan):
        story_dict = story_plan.model_dump(mode="json")
        story_pace = story_plan.pace.value.value if story_plan.pace else None
    else:
        story_dict = story_plan

    style_cfg = style_config if isinstance(style_config, dict) else {}
    resolved_pace = (
        pace
        or extract_intent_value(intent, "pace")
        or story_pace
        or "medium"
    )
    resolved_color = (
        color_grade
        or style_cfg.get("color_grade")
        or extract_intent_value(intent, "color_grade")
        or extract_intent_value(intent, "color")
    )
    caption_list = list(captions or [])

    result = await evaluator.evaluate({
        "timeline": timeline_entries,
        "audio_segments": resolved_audio,
        "captions": caption_list,
        "has_dialogue": resolved_dialogue,
        "pace": resolved_pace,
        "color_grade": resolved_color,
        "requested_captions": bool(caption_list),
        "story_plan": story_dict,
    })

    scores = result["scores"]
    overall = result["overall_score"]
    will_retry = retry_manager.should_retry(overall, retry_count, threshold=threshold)
    strategy = retry_manager.get_retry_strategy(result["feedback"], scores, threshold=threshold)

    return {
        "overall_score": overall,
        "scores": scores,
        "feedback": result["feedback"],
        "should_retry": will_retry,
        "retry_strategy": strategy,
        "critic_score": overall,
        "critic_feedback": {
            "scores": scores,
            "feedback": result["feedback"],
            "retry_strategy": strategy,
        },
        "story_score": scores["story_quality"],
        "pacing_score": scores["pacing"],
        "music_sync_score": scores["music_sync"],
        "caption_score": scores["caption_timing"],
        "visual_score": scores["visual_consistency"],
    }


async def run_render_stage(
    *,
    timeline_ir: TimelineIR | dict[str, Any] | None,
    output_path: str | None = None,
    edit_result: dict[str, Any] | None = None,
    on_progress=None,
    renderer: MediaRenderer | None = None,
) -> dict[str, Any]:
    """Layer 13: Render Farm generates final output via MediaRenderer."""
    if not timeline_ir:
        return {
            "render_output": {
                "success": False,
                "skipped": True,
                "errors": ["No timeline_ir available to render"],
            }
        }

    ir = _as_timeline_ir(timeline_ir)
    edit_res = edit_result or {}
    resolved_output = (
        edit_res.get("output_path")
        or output_path
        or str(Path(tempfile.gettempdir()) / "monta_renders" / f"{ir.project_id}.mp4")
    )

    if edit_res and edit_res.get("valid") is False:
        return {
            "render_output": {
                "success": False,
                "skipped": True,
                "output_path": resolved_output,
                "errors": edit_res.get("errors", []),
            }
        }

    active_renderer = renderer or MediaRenderer()
    result = await active_renderer.render(ir, output_path=resolved_output, on_progress=on_progress)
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


__all__ = [
    "extract_intent_value",
    "resolve_style_sync",
    "run_audio_stage",
    "run_critic_stage",
    "run_edit_compile_stage",
    "run_render_stage",
    "run_style_stage",
    "run_timeline_stage",
]
