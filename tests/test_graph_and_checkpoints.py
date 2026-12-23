"""
Focused unit tests for:
- Master orchestration graph Layers 8–13 nodes and full graph flow
- Critic graph with real evaluator & retry logic
- Redis-backed CheckpointStore and automatic in-memory fallback
- Edit Executor helpers (FFmpegRunner, ColorGrading, TransitionEngine, AudioSync)
- Timeline Generator helpers (ClipSelector, TransitionPlanner)
- Speech WordAligner
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from orchestration.graphs.critic_graph import build_critic_graph
from orchestration.graphs.master_graph import (
    apply_style_node,
    evaluate_node,
    execute_edits_node,
    generate_timeline_node,
    process_audio_node,
    render_node,
    should_retry,
)
from orchestration.state.checkpoints import CheckpointStore
from services.edit_executor.audio_sync import AudioSync
from services.edit_executor.color_grading import ColorGrading
from services.edit_executor.ffmpeg_runner import FFmpegRunner
from services.edit_executor.transitions import TransitionEngine
from services.render_farm.output_validator import RenderResult
from services.timeline_generator.clip_selector import ClipSelector
from services.timeline_generator.transition_planner import TransitionPlanner
from shared.contracts.clip import TechnicalMetadata
from shared.contracts.context import ContextPack, PlatformSpec, UserPreferences
from shared.contracts.explain import Explained, Score
from shared.contracts.intent import IntentAnalysis
from shared.contracts.story import (
    StoryPlan,
    StoryReasoning,
    TimelineSegment,
    ValidationReport,
)
from shared.contracts.timeline import TimelineIR
from shared.contracts.vocab import ColorGrade, Emotion, Genre, MusicStyle, Pace, Platform
from speech.alignment import WordAligner


# ---------------------------------------------------------------------------
# Helpers & Fixtures
# ---------------------------------------------------------------------------

def _make_context_and_story(tmp_path: Path, create_files: bool = True) -> tuple[ContextPack, StoryPlan]:
    c1_path = tmp_path / "c1.mp4"
    c2_path = tmp_path / "c2.mp4"
    if create_files:
        c1_path.write_bytes(b"fake-mp4-1")
        c2_path.write_bytes(b"fake-mp4-2")

    intent = IntentAnalysis(
        raw_prompt="cinematic dark travel reel with intense climax",
        normalized_prompt="cinematic dark travel reel with intense climax",
        genre=Explained(value=Genre.TRAVEL, confidence=0.9, reasoning="fixture"),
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
        path=str(c1_path),
        duration_s=6.0,
        fps=30.0,
        width=1920,
        height=1080,
        codec="h264",
        has_audio=True,
        file_size_bytes=100,
        fingerprint="fp1",
    )
    meta2 = TechnicalMetadata(
        clip_id="c2",
        path=str(c2_path),
        duration_s=6.0,
        fps=30.0,
        width=1920,
        height=1080,
        codec="h264",
        has_audio=False,
        file_size_bytes=100,
        fingerprint="fp2",
    )

    pack = ContextPack(
        project_id="proj_graph_1",
        user_id="user_1",
        user_prompt=intent.raw_prompt,
        intent=intent,
        user_preferences=UserPreferences(user_id="user_1"),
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

    cuts = (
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
            reasoning="calm intro",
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
            reasoning="hero shot",
        ),
    )
    story = StoryPlan(
        story_pattern="two_act_contrast",
        pattern_version=1,
        story_confidence=0.9,
        act_assignments={"act_1": ("c1",), "act_2": ("c2",)},
        timeline=cuts,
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


class _FakeAsyncRedis:
    """In-process async Redis double implementing the commands used by CheckpointStore."""

    def __init__(self):
        self.kv: dict[str, str] = {}
        self.zsets: dict[str, dict[str, float]] = {}
        self.sets: dict[str, set[str]] = {}
        self.closed = False

    async def set(self, key: str, value: str, ex: int | None = None):
        self.kv[key] = value
        return True

    async def get(self, key: str):
        return self.kv.get(key)

    async def delete(self, *keys: str) -> int:
        count = 0
        for k in keys:
            if k in self.kv:
                del self.kv[k]
                count += 1
            elif k in self.zsets:
                del self.zsets[k]
                count += 1
            elif k in self.sets:
                del self.sets[k]
                count += 1
        return count

    async def zadd(self, key: str, mapping: dict[str, float]):
        z = self.zsets.setdefault(key, {})
        z.update(mapping)
        return len(mapping)

    async def zrange(self, key: str, start: int, end: int) -> list[str]:
        items = sorted(self.zsets.get(key, {}).items(), key=lambda kv: kv[1])
        ids = [k for k, _ in items]
        return ids[start:] if end == -1 else ids[start : end + 1]

    async def zrevrange(self, key: str, start: int, end: int) -> list[str]:
        items = sorted(self.zsets.get(key, {}).items(), key=lambda kv: kv[1], reverse=True)
        ids = [k for k, _ in items]
        return ids[start:] if end == -1 else ids[start : end + 1]

    async def zrem(self, key: str, member: str) -> int:
        z = self.zsets.get(key, {})
        return 1 if z.pop(member, None) is not None else 0

    async def zcard(self, key: str) -> int:
        return len(self.zsets.get(key, {}))

    async def sadd(self, key: str, member: str) -> int:
        s = self.sets.setdefault(key, set())
        before = len(s)
        s.add(member)
        return len(s) - before

    async def srem(self, key: str, member: str) -> int:
        s = self.sets.get(key, set())
        if member in s:
            s.remove(member)
            return 1
        return 0

    async def smembers(self, key: str) -> set[str]:
        return set(self.sets.get(key, set()))

    async def aclose(self):
        self.closed = True


class _BrokenAsyncRedis:
    """Async Redis double that simulates an unreachable Redis server."""

    async def set(self, *args, **kwargs):
        raise ConnectionError("Redis connection refused")

    async def get(self, *args, **kwargs):
        raise ConnectionError("Redis connection refused")

    async def zrevrange(self, *args, **kwargs):
        raise ConnectionError("Redis connection refused")

    async def smembers(self, *args, **kwargs):
        raise ConnectionError("Redis connection refused")

    async def delete(self, *args, **kwargs):
        raise ConnectionError("Redis connection refused")


# ---------------------------------------------------------------------------
# 1. Master Graph Layers 8–13 Node Tests
# ---------------------------------------------------------------------------

async def test_master_graph_layers_8_to_13_nodes(tmp_path):
    pack, story = _make_context_and_story(tmp_path, create_files=True)
    state = {
        "project_id": pack.project_id,
        "user_id": pack.user_id,
        "raw_prompt": pack.user_prompt,
        "intent": pack.intent.model_dump(mode="json"),
        "context_pack": pack.model_dump(mode="json"),
        "story_plan": story.model_dump(mode="json"),
        "output_path": str(tmp_path / "final.mp4"),
    }

    # Layer 8: Style Engine
    s8 = await apply_style_node(state)
    state.update(s8)
    assert state["style_config"]["color_grade"] == "dark"
    assert state["style_config"]["music"] == "cinematic trailer"

    # Layer 9: Timeline Generator
    s9 = await generate_timeline_node(state)
    state.update(s9)
    assert len(state["timeline"]) == 2
    assert state["timeline"][1]["is_hero"] is True
    assert state["timeline"][1]["energy"] == 8.5
    ir = TimelineIR.model_validate(state["timeline_ir"])
    assert ir.total_duration_ms == 5000

    # Layer 10: Audio Studio
    s10 = await process_audio_node(state)
    state.update(s10)
    assert len(state["audio_config"]["tracks"]) >= 1
    assert state["audio_config"]["has_foreground_audio"] is True
    ir_with_audio = TimelineIR.model_validate(state["timeline_ir"])
    assert len(ir_with_audio.audio_segments) >= 1

    # Layer 11: Edit Executor (validate + compile)
    s11 = await execute_edits_node(state)
    state.update(s11)
    assert state["edit_result"]["valid"] is True
    assert state["edit_result"]["argv"][0] == "ffmpeg"
    assert state["edit_result"]["expected_duration_s"] == pytest.approx(ir_with_audio.render_duration_s, abs=0.05)

    # Layer 12: Critic System
    s12 = await evaluate_node(state)
    state.update(s12)
    assert state["critic_score"] >= 7.0
    assert state["should_retry"] is False
    assert should_retry(state) == "render"
    assert "retry_strategy" in state["critic_feedback"]

    # Layer 13: Render Farm (mock MediaRenderer.render to avoid full video decode of dummy bytes)
    fake_render = RenderResult(
        success=True,
        output_path=str(tmp_path / "final.mp4"),
        duration_s=5.0,
        file_size_bytes=4096,
        width=1080,
        height=1920,
        fps=30.0,
        video_codec="h264",
        audio_codec="aac",
        validation_passed=True,
        encoder_used="libx264",
        render_time_s=0.42,
    )
    with patch("orchestration.graphs.master_graph.MediaRenderer.render", new=AsyncMock(return_value=fake_render)):
        s13 = await render_node(state)
    assert s13["render_output"]["success"] is True
    assert s13["render_output"]["skipped"] is False
    assert s13["render_output"]["encoder_used"] == "libx264"


async def test_render_node_skips_cleanly_when_validation_failed(tmp_path):
    pack, story = _make_context_and_story(tmp_path, create_files=False)
    state = {
        "project_id": pack.project_id,
        "intent": pack.intent.model_dump(mode="json"),
        "context_pack": pack.model_dump(mode="json"),
        "story_plan": story.model_dump(mode="json"),
    }
    state.update(await apply_style_node(state))
    state.update(await generate_timeline_node(state))
    state.update(await execute_edits_node(state))
    assert state["edit_result"]["valid"] is False
    assert any(e["code"] == "source_not_found" for e in state["edit_result"]["errors"])

    res = await render_node(state)
    assert res["render_output"]["success"] is False
    assert res["render_output"]["skipped"] is True


# ---------------------------------------------------------------------------
# 2. Critic Graph Tests
# ---------------------------------------------------------------------------

async def test_critic_graph_handles_explained_intent_and_retry_logic():
    app = build_critic_graph().compile()

    poor_state = {
        "timeline": [
            {"clip_id": "c1", "start": 0.0, "end": 12.0, "energy": 3.0, "is_hero": False},
        ],
        "audio_config": {"tracks": []},
        "intent": {"pace": {"value": "fast", "confidence": 0.9}, "color_grade": {"value": "dark"}},
        "retry_count": 0,
    }
    result = await app.ainvoke(poor_state)
    assert result["critic_score"] < 7.0
    assert result["should_retry"] is True
    assert result["retry_count"] == 1
    assert "pacing" in result["critic_feedback"]["retry_strategy"]["focus_areas"]


# ---------------------------------------------------------------------------
# 3. Redis + In-Memory Fallback Checkpointing Tests
# ---------------------------------------------------------------------------

async def test_checkpoint_store_with_redis_client():
    fake_redis = _FakeAsyncRedis()
    store = CheckpointStore(redis_client=fake_redis, namespace="test:cp")

    cp1 = await store.save("thread-1", {"project_id": "p1", "step": 1}, step="parse_prompt")
    cp2 = await store.save("thread-1", {"project_id": "p1", "step": 2}, step="director")
    await store.save("thread-2", {"project_id": "p2", "step": 1}, step="parse_prompt")

    assert store.using_fallback is False

    latest = await store.load("thread-1")
    assert latest is not None and latest["checkpoint_id"] == cp2["checkpoint_id"]
    assert latest["state"]["step"] == 2

    specific = await store.load("thread-1", checkpoint_id=cp1["checkpoint_id"])
    assert specific is not None and specific["state"]["step"] == 1

    by_project = await store.list_checkpoints(project_id="p1")
    assert len(by_project) == 2
    assert [c["step"] for c in by_project] == ["parse_prompt", "director"]

    all_cps = await store.list_checkpoints()
    assert len(all_cps) == 3

    deleted_one = await store.delete("thread-1", checkpoint_id=cp1["checkpoint_id"])
    assert deleted_one == 1
    assert len(await store.list_checkpoints(thread_id="thread-1")) == 1

    deleted_thread = await store.delete("thread-1")
    assert deleted_thread == 1
    assert await store.load("thread-1") is None


async def test_checkpoint_store_falls_back_cleanly_when_redis_unavailable():
    store = CheckpointStore(redis_client=_BrokenAsyncRedis(), namespace="test:fallback")

    saved = await store.save("t-fb", {"project_id": "p-fb", "critic_score": 8.4}, step="evaluate")
    assert store.using_fallback is True

    loaded = await store.load("t-fb")
    assert loaded is not None
    assert loaded["checkpoint_id"] == saved["checkpoint_id"]
    assert loaded["state"]["critic_score"] == 8.4

    listed = await store.list_checkpoints(project_id="p-fb")
    assert len(listed) == 1

    deleted = await store.delete("t-fb")
    assert deleted == 1
    assert await store.load("t-fb") is None


# ---------------------------------------------------------------------------
# 4. Edit Executor Services (FFmpegRunner, ColorGrading, TransitionEngine, AudioSync)
# ---------------------------------------------------------------------------

async def _make_real_mp4(path: Path, duration_s: float = 1.5, color: str = "blue") -> str:
    runner = FFmpegRunner(threads=2)
    await runner._run([
        "-f", "lavfi", "-i", f"color=c={color}:s=320x240:d={duration_s}",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration_s}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
        str(path),
    ])
    return str(path)


async def _make_real_wav(path: Path, duration_s: float = 2.0) -> str:
    runner = FFmpegRunner(threads=2)
    await runner._run([
        "-f", "lavfi", "-i", f"sine=frequency=220:duration={duration_s}",
        str(path),
    ])
    return str(path)


async def test_ffmpeg_runner_color_grading_transitions_and_audio_sync(tmp_path):
    clip_a = await _make_real_mp4(tmp_path / "a.mp4", duration_s=1.5, color="red")
    clip_b = await _make_real_mp4(tmp_path / "b.mp4", duration_s=1.5, color="green")
    audio_wav = await _make_real_wav(tmp_path / "beat.wav", duration_s=2.0)

    runner = FFmpegRunner(threads=2)

    # cut_clip
    cut_out = await runner.cut_clip(clip_a, 0.2, 1.0, str(tmp_path / "cut.mp4"))
    assert Path(cut_out).is_file() and Path(cut_out).stat().st_size > 0

    # concat_clips
    concat_out = await runner.concat_clips([clip_a, clip_b], str(tmp_path / "concat.mp4"))
    assert Path(concat_out).is_file()
    assert await runner.probe_duration(concat_out) >= 2.5

    # resize
    resized = await runner.resize(clip_a, 160, 120, str(tmp_path / "resized.mp4"))
    assert Path(resized).is_file()

    # ColorGrading (filter fallback & exposure)
    grader = ColorGrading(runner=runner, luts_dir=tmp_path / "no_luts")
    assert "eq=" in grader.build_grade_filter("orange_teal")
    graded = await grader.apply_grade(clip_a, "dark", str(tmp_path / "graded.mp4"))
    assert Path(graded).is_file()
    exposed = await grader.adjust_exposure(clip_a, 0.3, str(tmp_path / "exposed.mp4"))
    assert Path(exposed).is_file()

    # TransitionEngine
    transitions = TransitionEngine(runner=runner, output_dir=tmp_path / "trans")
    assert transitions.resolve_xfade("crossfade") == "fade"
    assert transitions.resolve_xfade("cut") is None
    xfaded = await transitions.apply(clip_a, clip_b, "dissolve", str(tmp_path / "xfade.mp4"), duration=0.4)
    assert Path(xfaded).is_file()

    # AudioSync (beat alignment + muxing)
    syncer = AudioSync(runner=runner, default_bpm=120.0)
    timeline = [
        {"clip_id": "a", "start": 0.0, "end": 0.92},
        {"clip_id": "b", "start": 0.92, "end": 2.0},
    ]
    synced_path = await syncer.sync(
        concat_out,
        audio_wav,
        timeline,
        output_path=str(tmp_path / "synced.mp4"),
        bpm=120.0,
        max_shift_s=0.2,
    )
    assert Path(synced_path).is_file()
    # 120 BPM has a beat at 1.0s, within 0.2s of 0.92s
    assert timeline[0]["end"] == 1.0
    assert timeline[1]["start"] == 1.0
    assert timeline[0]["beat_aligned"] is True


# ---------------------------------------------------------------------------
# 5. Timeline Generator Helpers (ClipSelector & TransitionPlanner)
# ---------------------------------------------------------------------------

async def test_clip_selector_ranks_by_theme_and_energy():
    selector = ClipSelector()
    clips = [
        {"clip_id": "calm_1", "emotion": "calm", "scene_type": "beach", "energy": 2.5, "quality_score": 0.8},
        {"clip_id": "hype_1", "emotion": "intense", "scene_type": "gym", "activities": ["deadlift"], "energy": 9.0, "is_hero": True, "quality_score": 0.9},
        {"clip_id": "mid_1", "emotion": "focused", "scene_type": "gym", "energy": 5.5, "quality_score": 0.7},
    ]

    climax = await selector.select("high energy gym climax hero", clips, max_clips=2)
    assert [c["clip_id"] for c in climax] == ["hype_1", "mid_1"]

    opener = await selector.select("calm beach intro", clips, max_clips=1)
    assert opener[0]["clip_id"] == "calm_1"

    filtered = await selector.select("gym climax", clips, exclude_ids={"hype_1"})
    assert all(c["clip_id"] != "hype_1" for c in filtered)


async def test_transition_planner_assigns_context_aware_transitions():
    planner = TransitionPlanner()
    timeline = [
        {"clip_id": "c1", "start": 0.0, "end": 2.0, "act": 1, "energy": 3.0},
        {"clip_id": "c2", "start": 2.0, "end": 4.0, "act": 2, "energy": 5.0},
        {"clip_id": "c3", "start": 4.0, "end": 6.0, "act": 2, "energy": 8.5, "is_hero": True},
        {"clip_id": "c4", "start": 6.0, "end": 6.4, "act": 2, "energy": 6.0},  # short clip < 0.8s
    ]

    planned = await planner.plan_transitions(timeline, {"cut_speed": "fast", "transitions": "cut"})
    assert planned[0]["transition"] == "cut"
    assert planned[1]["transition"] == "flash"   # act change in fast cut_speed
    assert planned[2]["transition"] == "flash"   # hero entry in fast cut_speed
    assert planned[3]["transition"] == "cut"     # short-clip guard
    assert all(entry["transition"] in TransitionPlanner.TRANSITION_TYPES for entry in planned)


# ---------------------------------------------------------------------------
# 6. Speech WordAligner Tests
# ---------------------------------------------------------------------------

async def test_word_aligner_native_and_interpolated():
    aligner = WordAligner()
    segments = [
        {
            "start": 0.0,
            "end": 1.2,
            "text": "Hello world",
            "words": [
                {"word": " Hello ", "start": 0.0, "end": 0.5, "probability": 0.98},
                {"word": "world", "start": 0.5, "end": 1.2, "probability": 0.95},
            ],
        },
        {
            "start": 1.5,
            "end": 3.5,
            "text": "Push harder, never quit!",
        },
    ]

    words = await aligner.align(segments)
    assert [w["word"] for w in words] == ["Hello", "world", "Push", "harder,", "never", "quit!"]
    assert words[0]["start"] == 0.0 and words[0]["end"] == 0.5
    assert words[2]["start"] == 1.5 and words[-1]["end"] == 3.5
    # Verify monotonic non-overlapping timestamps
    for prev, curr in zip(words, words[1:]):
        assert prev["start"] <= prev["end"] <= curr["start"] <= curr["end"]

    chunks = aligner.group_words(words, max_words=2, max_duration=1.5)
    assert len(chunks) == 3
    assert chunks[0]["text"] == "Hello world"
