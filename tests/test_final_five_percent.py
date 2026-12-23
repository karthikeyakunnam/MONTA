"""
Verification tests for the shared pipeline stage core (orchestration/stages.py),
master_graph parity, worker sharing, and live calibration + DecisionRecorder wiring.
"""

from __future__ import annotations

import random
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from orchestration.graphs.master_graph import (
    apply_style_node,
    evaluate_node,
    execute_edits_node,
    generate_timeline_node,
    process_audio_node,
    render_node,
)
from orchestration.pipeline import build_decision_recorder, build_pipeline, load_calibrator
from orchestration.stages import (
    run_audio_stage,
    run_critic_stage,
    run_edit_compile_stage,
    run_render_stage,
    run_style_stage,
    run_timeline_stage,
)
from services.render_farm.output_validator import RenderResult
from shared.calibration import Calibrator, DecisionRecorder, InMemoryCalibrationStore
from shared.contracts.clip import TechnicalMetadata
from shared.contracts.context import ContextPack, PlatformSpec, UserPreferences
from shared.contracts.explain import Explained, Score
from shared.contracts.intent import IntentAnalysis
from shared.contracts.story import StoryPlan, StoryReasoning, TimelineSegment, ValidationReport
from shared.contracts.timeline import TimelineIR
from shared.contracts.vocab import ColorGrade, Emotion, Genre, MusicStyle, Pace, Platform
from shared.providers.registry import ProviderBundle


def _fixture_pack_and_story(tmp_path: Path) -> tuple[ContextPack, StoryPlan]:
    c1 = tmp_path / "clip1.mp4"
    c2 = tmp_path / "clip2.mp4"
    c1.write_bytes(b"mp4-1")
    c2.write_bytes(b"mp4-2")

    intent = IntentAnalysis(
        raw_prompt="dark cinematic fitness edit with high-energy climax",
        normalized_prompt="dark cinematic fitness edit with high-energy climax",
        genre=Explained(value=Genre.FITNESS, confidence=0.9, reasoning="fixture"),
        emotion=Explained(value=Emotion.INSPIRING, confidence=0.85, reasoning="fixture"),
        pace=Explained(value=Pace.MEDIUM, confidence=0.85, reasoning="fixture"),
        color_grade=Explained(value=ColorGrade.DARK, confidence=0.9, reasoning="fixture"),
        music_style=Explained(value=MusicStyle.CINEMATIC_TRAILER, confidence=0.85, reasoning="fixture"),
        target_platform=Explained(value=Platform.TIKTOK, confidence=0.9, reasoning="fixture"),
        overall_confidence=0.88,
        extractors=("test:fixture",),
    )

    meta1 = TechnicalMetadata(
        clip_id="c1",
        path=str(c1),
        duration_s=6.0,
        fps=30.0,
        width=1920,
        height=1080,
        codec="h264",
        has_audio=True,
        file_size_bytes=128,
        fingerprint="fp1",
    )
    meta2 = TechnicalMetadata(
        clip_id="c2",
        path=str(c2),
        duration_s=6.0,
        fps=30.0,
        width=1920,
        height=1080,
        codec="h264",
        has_audio=False,
        file_size_bytes=128,
        fingerprint="fp2",
    )

    pack = ContextPack(
        project_id="proj_parity_1",
        user_id="user_parity_1",
        user_prompt=intent.raw_prompt,
        intent=intent,
        user_preferences=UserPreferences(user_id="user_parity_1"),
        video_metadata=(meta1, meta2),
        platform=PlatformSpec(
            platform=Platform.TIKTOK,
            max_duration_s=60.0,
            ideal_duration_s=(15.0, 30.0),
            aspect_ratio="9:16",
            resolution="1080x1920",
            short_form=True,
        ),
    )

    story = StoryPlan(
        story_pattern="two_act_contrast",
        pattern_version=1,
        story_confidence=0.9,
        act_assignments={"act_1": ("c1",), "act_2": ("c2",)},
        timeline=(
            TimelineSegment(
                index=0,
                clip_id="c1",
                act_id="act_1",
                start=0.0,
                end=2.5,
                source_in=0.0,
                source_out=2.5,
                energy=3.5,
                purpose="opener",
                reasoning="setup",
            ),
            TimelineSegment(
                index=1,
                clip_id="c2",
                act_id="act_2",
                start=2.5,
                end=5.0,
                source_in=0.5,
                source_out=3.0,
                energy=8.5,
                is_hero=True,
                purpose="climax",
                reasoning="hero payoff",
            ),
        ),
        pace=Explained(value=Pace.MEDIUM, confidence=0.9, reasoning="fixture"),
        emotion=Explained(value=Emotion.INSPIRING, confidence=0.85, reasoning="fixture"),
        reasoning=StoryReasoning(
            pattern_selection="two_act_contrast",
            candidates=(),
            adaptations=(),
            pacing="medium",
            emotion="inspiring",
            clip_decisions=(),
            acts=(),
        ),
        story_score=Score(value=8.5, confidence=0.9, reasoning="fixture"),
        emotion_score=Score(value=8.0, confidence=0.9, reasoning="fixture"),
        pacing_score=Score(value=8.2, confidence=0.9, reasoning="fixture"),
        visual_score=Score(value=8.0, confidence=0.9, reasoning="fixture"),
        total_duration_s=5.0,
        target_duration_s=5.0,
        hero_clip_id="c2",
        validation=ValidationReport(passed=True, summary="ok", rules_checked=()),
        algorithm_version="1.0",
    )
    return pack, story


async def test_shared_stages_and_master_graph_parity(tmp_path):
    """Every Layers 8–13 master_graph node produces the exact same output as orchestration/stages.py."""
    pack, story = _fixture_pack_and_story(tmp_path)
    out_file = str(tmp_path / "parity_out.mp4")

    state = {
        "project_id": pack.project_id,
        "user_id": pack.user_id,
        "raw_prompt": pack.user_prompt,
        "intent": pack.intent.model_dump(mode="json"),
        "context_pack": pack.model_dump(mode="json"),
        "story_plan": story.model_dump(mode="json"),
        "output_path": out_file,
    }

    # Layer 8: Style
    direct_style = await run_style_stage(context_pack=pack)
    node_style = await apply_style_node(state)
    assert node_style == {"style_config": direct_style}
    state.update(node_style)

    # Layer 9: Timeline
    direct_timeline = run_timeline_stage(
        story_plan=story,
        context_pack=pack,
        style_override=direct_style,
    )
    node_timeline = await generate_timeline_node(state)
    assert node_timeline == direct_timeline
    state.update(node_timeline)

    # Layer 10: Audio
    direct_audio = await run_audio_stage(
        timeline_ir=TimelineIR.model_validate(direct_timeline["timeline_ir"]),
        style_config=direct_style,
    )
    node_audio = await process_audio_node(state)
    assert node_audio["audio_config"]["style"] == direct_audio["audio_config"]["style"]
    assert node_audio["audio_config"]["has_foreground_audio"] == direct_audio["audio_config"]["has_foreground_audio"]
    assert len(node_audio["audio_config"]["tracks"]) == len(direct_audio["audio_config"]["tracks"])
    assert node_audio["has_dialogue"] == direct_audio["has_dialogue"]
    state.update(node_audio)

    # Layer 11: Edit compile
    direct_edit = run_edit_compile_stage(
        timeline_ir=state["timeline_ir"],
        output_path=out_file,
    )
    node_edit = await execute_edits_node(state)
    assert node_edit == direct_edit
    state.update(node_edit)

    # Layer 12: Critic
    direct_critic = await run_critic_stage(
        timeline=state["timeline"],
        audio_tracks=state["audio_config"]["tracks"],
        has_dialogue=state["has_dialogue"],
        intent=state["intent"],
        style_config=state["style_config"],
        story_plan=state["story_plan"],
        retry_count=0,
    )
    node_critic = await evaluate_node(state)
    assert node_critic["critic_score"] == direct_critic["critic_score"]
    assert node_critic["critic_feedback"] == direct_critic["critic_feedback"]
    assert node_critic["should_retry"] == direct_critic["should_retry"]
    assert node_critic["story_score"] == direct_critic["story_score"]
    assert node_critic["pacing_score"] == direct_critic["pacing_score"]
    state.update(node_critic)

    # Layer 13: Render
    fake_render = RenderResult(
        success=True,
        output_path=out_file,
        duration_s=5.0,
        file_size_bytes=2048,
        width=1080,
        height=1920,
        fps=30.0,
        video_codec="h264",
        audio_codec="aac",
        validation_passed=True,
        encoder_used="libx264",
        render_time_s=0.15,
    )
    with patch("services.render_farm.renderer.MediaRenderer.render", new=AsyncMock(return_value=fake_render)):
        direct_render = await run_render_stage(
            timeline_ir=state["timeline_ir"],
            output_path=out_file,
            edit_result=state["edit_result"],
        )
        node_render = await render_node(state)
    assert node_render == direct_render
    assert node_render["render_output"]["success"] is True


def test_worker_imports_shared_stage_core():
    """Verify workers/tasks/pipeline_tasks.py imports run_style_stage and run_critic_stage from orchestration.stages."""
    import workers.tasks.pipeline_tasks as worker_tasks

    assert worker_tasks.run_style_stage is run_style_stage
    assert worker_tasks.run_critic_stage is run_critic_stage


async def test_live_calibrator_loads_from_env_and_wires_pipeline(tmp_path, monkeypatch):
    """MONTA_CALIBRATION_PATH loads a fitted Calibrator and passes it to IntentEngine & VideoIntelligenceTeam."""
    store = InMemoryCalibrationStore()
    recorder = DecisionRecorder(store)
    rng = random.Random(42)
    for _ in range(300):
        raw = rng.random()
        did = await recorder.record_scalar(component="intent", field="pace", value="fast", confidence=raw)
        await recorder.record_outcome(did, correct=(rng.random() < raw ** 2), source="golden")

    cal = await Calibrator.refit(store)
    cal_path = tmp_path / "live_calibrator.json"
    cal.save(cal_path)

    monkeypatch.setenv("MONTA_CALIBRATION_PATH", str(cal_path))
    monkeypatch.setenv("MONTA_LOCAL_VISION", "0")
    monkeypatch.delenv("MONTA_RECORD_DECISIONS", raising=False)
    monkeypatch.delenv("MONTA_CALIBRATION_DSN", raising=False)

    pipeline = build_pipeline(providers=ProviderBundle(text=None, vision=None))
    assert pipeline.intent_engine.calibrator is not None
    assert pipeline.team.calibrator is pipeline.intent_engine.calibrator

    intent = await pipeline.interpret("fast gym edit", project_id="proj_cal_1")
    assert intent.pace.raw_confidence is not None
    assert intent.pace.confidence == pytest.approx(
        pipeline.intent_engine.calibrator.apply("intent", "pace", intent.pace.raw_confidence)
    )


def test_calibrator_graceful_fallback_when_unset_missing_or_corrupt(tmp_path, monkeypatch):
    """Missing, unset, or invalid MONTA_CALIBRATION_PATH falls back cleanly to None."""
    monkeypatch.delenv("MONTA_CALIBRATION_PATH", raising=False)
    assert load_calibrator() is None

    monkeypatch.setenv("MONTA_CALIBRATION_PATH", str(tmp_path / "does_not_exist.json"))
    assert load_calibrator() is None

    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not valid json", encoding="utf-8")
    monkeypatch.setenv("MONTA_CALIBRATION_PATH", str(corrupt))
    assert load_calibrator() is None

    monkeypatch.setenv("MONTA_LOCAL_VISION", "0")
    pipeline = build_pipeline(providers=ProviderBundle(text=None, vision=None))
    assert pipeline.intent_engine.calibrator is None
    assert pipeline.team.calibrator is None


async def test_decision_recorder_records_intent_decisions_when_enabled(monkeypatch):
    """DecisionRecorder records intent decisions during interpret() when configured."""
    monkeypatch.delenv("MONTA_CALIBRATION_PATH", raising=False)
    monkeypatch.delenv("MONTA_CALIBRATION_DSN", raising=False)
    monkeypatch.setenv("MONTA_LOCAL_VISION", "0")

    # Disabled by default
    monkeypatch.delenv("MONTA_RECORD_DECISIONS", raising=False)
    assert build_decision_recorder() is None

    # Enabled via env flag
    monkeypatch.setenv("MONTA_RECORD_DECISIONS", "1")
    env_pipeline = build_pipeline(providers=ProviderBundle(text=None, vision=None))
    assert env_pipeline.decision_recorder is not None
    await env_pipeline.interpret("fast motivational gym reel", project_id="proj_rec_env")
    env_records = env_pipeline.decision_recorder.store.decisions
    assert len(env_records) >= 4
    assert all(rec.project_id == "proj_rec_env" for rec in env_records.values())
    assert {"genre", "emotion", "pace", "target_platform"} <= {rec.field for rec in env_records.values()}

    # Explicit store injection
    store = InMemoryCalibrationStore()
    recorder = DecisionRecorder(store)
    explicit_pipeline = build_pipeline(providers=ProviderBundle(text=None, vision=None), decision_recorder=recorder)
    await explicit_pipeline.interpret("dark cinematic travel vlog", project_id="proj_rec_explicit")
    assert len(store.decisions) >= 4
    assert all(rec.project_id == "proj_rec_explicit" for rec in store.decisions.values())
