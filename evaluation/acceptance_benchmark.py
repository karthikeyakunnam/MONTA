"""
MONTA — Real-World Acceptance Benchmark
=========================================
End-to-end automated acceptance suite running on real synthesized multi-scene
video and real spoken multi-voice audio (FFmpeg + macOS ``say`` + background
noise).

Validates:
  1. End-to-end real-media pipeline (analysis -> story -> timeline -> render ->
     output validation) with empty-cache cold-start repeatability across 2
     independent empty caches.
  2. Multi-speaker / noisy-footage Whisper transcription (local ``base`` model)
     + word-aligned SRT/ASS captions + FFmpeg caption burn-in verification.
  3. Objective proof of every product expansion feature with real FFprobe,
     audio-level, and retrieval assertions:
     - TTS Voiceover (48kHz stereo, peak < 0 dBFS, syncable to video)
     - DJ Remix (tempo-adjusted, continuity, non-clipping, valid duration)
     - Mashup (2-track synchronized blend & crossfade, non-clipping)
     - Beat Extension (seamless loop to exact target duration ±0.15s, no clip)
     - Qdrant Semantic Memory (persistent upsert, top-1 accuracy, tenant isolation)
     - Indian Languages (9 languages: hi, te, ta, kn, ml, mr, bn, gu, pa) with
       full multi-clause intent understanding (genre + pace + emotion +
       duration + pacing arc).

Run directly:
    python3 -m evaluation.acceptance_benchmark
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from evaluation.story_judge import HeuristicStoryJudge
from memory.embeddings import EmbeddingGenerator
from memory.narrative_memory import InMemoryNarrativeStore, InMemoryPreferenceStore, NarrativeLearner
from memory.qdrant_client import MontaQdrantClient
from orchestration.agents.intelligence import (
    FFmpegMediaBackend,
    FileIntelligenceCache,
    VideoIntelligenceTeam,
)
from orchestration.agents.story import DEFAULT_LIBRARY, StoryArchitect, TimelineValidator
from orchestration.pipeline import MontaPipeline
from services.audio_studio.beat_extension import BeatExtender
from services.audio_studio.dj_remix import DJRemix
from services.audio_studio.mashup import MashupEngine
from services.audio_studio.music_generator import MusicGenerator
from services.audio_studio.voiceover import VoiceoverGenerator
from services.context_composer import ContextComposer
from services.edit_executor.caption_engine import CaptionEngine
from services.prompt_engine import IntentEngine
from services.prompt_engine.lexical_extractor import LexicalIntentExtractor
from services.prompt_engine.normalizer import detect_languages
from shared.contracts.clip import ClipSource
from shared.contracts.timeline import TimelineIR
from shared.contracts.vocab import CaptionStyle
from speech.caption_generator import CaptionGenerator
from speech.transcriber import WhisperTranscriber


@dataclass
class GateResult:
    name: str
    passed: bool
    duration_s: float
    metrics: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


@dataclass
class AcceptanceReport:
    passed: bool
    total_gates: int
    passed_gates: int
    total_duration_s: float
    gates: list[GateResult]

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "total_gates": self.total_gates,
            "passed_gates": self.passed_gates,
            "total_duration_s": round(self.total_duration_s, 3),
            "gates": [asdict(g) for g in self.gates],
        }


# ---------------------------------------------------------------------------
# Media & FFprobe Helpers
# ---------------------------------------------------------------------------


def _require_tool(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise RuntimeError(f"Required tool '{name}' is not installed on PATH")
    return path


def discover_say_voices() -> tuple[str, str]:
    """Discover two distinct English macOS ``say`` voices available on the host."""
    say_bin = _require_tool("say")
    res = subprocess.run([say_bin, "-v", "?"], capture_output=True, text=True, check=True, timeout=15)
    installed: set[str] = set()
    for line in res.stdout.splitlines():
        if not line.strip():
            continue
        # Format: "Daniel              en_GB    # Hello!..."
        parts = line.split()
        if parts:
            installed.add(parts[0])
    preferred = ["Daniel", "Samantha", "Aman", "Fred", "Albert", "Karen", "Moira", "Tessa", "Alex"]
    chosen = [v for v in preferred if v in installed]
    if len(chosen) >= 2:
        return chosen[0], chosen[1]
    if len(chosen) == 1:
        return chosen[0], chosen[0]
    return "Alex", "Alex"


def synthesize_speech_wav(text: str, out_wav: Path, voice: str | None = None, rate_wpm: int = 165) -> Path:
    """Synthesize real spoken audio via macOS ``say`` -> 48kHz stereo WAV."""
    say_bin = _require_tool("say")
    ffmpeg_bin = _require_tool("ffmpeg")
    aiff_path = out_wav.with_suffix(".aiff")
    cmd = [say_bin, "-r", str(rate_wpm), "-o", str(aiff_path)]
    if voice:
        cmd.extend(["-v", voice])
    cmd.append(text)
    subprocess.run(cmd, check=True, capture_output=True, timeout=30)
    try:
        subprocess.run(
            [
                ffmpeg_bin, "-y", "-v", "error",
                "-i", str(aiff_path),
                "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
                str(out_wav),
            ],
            check=True,
            capture_output=True,
            timeout=30,
        )
    finally:
        aiff_path.unlink(missing_ok=True)
    return out_wav


def probe_media(path: str | Path) -> dict[str, Any]:
    """Probe audio/video streams and format metadata via ffprobe."""
    ffprobe_bin = _require_tool("ffprobe")
    res = subprocess.run(
        [
            ffprobe_bin, "-v", "quiet",
            "-print_format", "json",
            "-show_streams", "-show_format",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    data = json.loads(res.stdout)
    fmt = data.get("format", {})
    v_streams = [s for s in data.get("streams", []) if s.get("codec_type") == "video"]
    a_streams = [s for s in data.get("streams", []) if s.get("codec_type") == "audio"]
    info: dict[str, Any] = {
        "duration_s": float(fmt.get("duration", 0.0)),
        "size_bytes": int(fmt.get("size", Path(path).stat().st_size)),
        "has_video": bool(v_streams),
        "has_audio": bool(a_streams),
    }
    if v_streams:
        vs = v_streams[0]
        info.update({
            "width": int(vs["width"]),
            "height": int(vs["height"]),
            "video_codec": vs["codec_name"],
            "video_duration_s": float(vs.get("duration", info["duration_s"])),
        })
    if a_streams:
        aus = a_streams[0]
        info.update({
            "sample_rate": int(aus["sample_rate"]),
            "channels": int(aus["channels"]),
            "audio_codec": aus["codec_name"],
            "audio_duration_s": float(aus.get("duration", info["duration_s"])),
        })
    return info


def measure_audio_levels(path: str | Path) -> dict[str, float]:
    """Measure max_volume and mean_volume in dBFS via FFmpeg volumedetect."""
    ffmpeg_bin = _require_tool("ffmpeg")
    res = subprocess.run(
        [ffmpeg_bin, "-v", "info", "-i", str(path), "-af", "volumedetect", "-f", "null", "-"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    max_db = None
    mean_db = None
    for line in res.stderr.splitlines():
        if "max_volume:" in line:
            max_db = float(line.split("max_volume:")[1].strip().replace(" dB", ""))
        elif "mean_volume:" in line:
            mean_db = float(line.split("mean_volume:")[1].strip().replace(" dB", ""))
    if max_db is None or mean_db is None:
        raise RuntimeError(f"volumedetect failed to report levels for {path}")
    return {"max_volume_db": max_db, "mean_volume_db": mean_db}


def count_long_silences(path: str | Path, noise_db: float = -55.0, min_duration_s: float = 0.75) -> int:
    """Count silent dropouts longer than ``min_duration_s`` via silencedetect."""
    ffmpeg_bin = _require_tool("ffmpeg")
    res = subprocess.run(
        [
            ffmpeg_bin, "-v", "info", "-i", str(path),
            "-af", f"silencedetect=noise={noise_db}dB:d={min_duration_s}",
            "-f", "null", "-",
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    return sum(1 for line in res.stderr.splitlines() if "silence_duration:" in line)


def verify_full_decode(path: str | Path) -> None:
    """Verify full frame/sample decoding without errors via FFmpeg."""
    ffmpeg_bin = _require_tool("ffmpeg")
    subprocess.run(
        [ffmpeg_bin, "-v", "error", "-i", str(path), "-f", "null", "-"],
        check=True,
        capture_output=True,
        timeout=60,
    )


def extract_frame_png(video_path: str | Path, time_s: float, out_png: Path) -> Path:
    ffmpeg_bin = _require_tool("ffmpeg")
    subprocess.run(
        [
            ffmpeg_bin, "-y", "-v", "error",
            "-ss", f"{time_s:.3f}",
            "-i", str(video_path),
            "-frames:v", "1",
            str(out_png),
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )
    return out_png


def synthesize_multiscene_spoken_clip(
    out_mp4: Path,
    duration_s: float,
    colors: tuple[str, str],
    speech_text: str,
    voice: str,
    noise_amplitude: float = 0.012,
) -> Path:
    """Create a real multi-scene H.264/AAC MP4 with animated scenes + real speech + ambient noise."""
    ffmpeg_bin = _require_tool("ffmpeg")
    speech_wav = out_mp4.with_suffix(".speech.wav")
    synthesize_speech_wav(speech_text, speech_wav, voice=voice)
    half = duration_s / 2.0
    c1, c2 = colors
    try:
        filter_complex = (
            f"color=c={c1}:s=640x360:d={half:.2f}:r=30,drawbox=x='mod(t*120,560)':y=80:w=80:h=80:color=white@0.8:t=fill[v0];"
            f"color=c={c2}:s=640x360:d={half:.2f}:r=30,drawbox=x='mod(t*180,560)':y=200:w=100:h=60:color=yellow@0.8:t=fill[v1];"
            f"[v0][v1]concat=n=2:v=1:a=0[vout];"
            f"anoisesrc=color=pink:sample_rate=48000:amplitude={noise_amplitude}:d={duration_s:.2f}[n];"
            f"[0:a]apad=whole_dur={duration_s:.2f},atrim=0:{duration_s:.2f}[sp];"
            f"[sp][n]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.90,aformat=sample_rates=48000:channel_layouts=stereo[aout]"
        )
        subprocess.run(
            [
                ffmpeg_bin, "-y", "-v", "error",
                "-i", str(speech_wav),
                "-filter_complex", filter_complex,
                "-map", "[vout]", "-map", "[aout]",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "128k",
                "-t", f"{duration_s:.2f}",
                str(out_mp4),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
    finally:
        speech_wav.unlink(missing_ok=True)
    return out_mp4


def synthesize_multispeaker_noisy_video(
    out_mp4: Path,
    speaker_lines: list[tuple[str, str]],
    noise_amplitude: float = 0.012,
) -> tuple[Path, float]:
    """Create a multi-speaker video with distinct macOS ``say`` voices + pink background noise."""
    ffmpeg_bin = _require_tool("ffmpeg")
    work = out_mp4.parent
    wav_files: list[Path] = []
    try:
        for idx, (voice, line) in enumerate(speaker_lines):
            w = work / f"spk_{idx}.wav"
            synthesize_speech_wav(line, w, voice=voice, rate_wpm=155)
            wav_files.append(w)

        # Concatenate speakers with a 0.6s silence pause between them
        inputs: list[str] = []
        for w in wav_files:
            inputs.extend(["-i", str(w)])

        # Build audio concat with 0.6s gap between speakers
        concat_parts = []
        stream_refs = []
        for i in range(len(wav_files)):
            stream_refs.append(f"[{i}:a]")
            if i < len(wav_files) - 1:
                concat_parts.append(f"anullsrc=r=48000:cl=stereo:d=0.6[gap{i}]")
                stream_refs.append(f"[gap{i}]")

        n_segments = len(stream_refs)
        prefix = (";".join(concat_parts) + ";") if concat_parts else ""
        mixed_wav = work / "multispeaker_mixed.wav"
        fc = (
            f"{prefix}{''.join(stream_refs)}concat=n={n_segments}:v=0:a=1[speech];"
            f"anoisesrc=color=pink:sample_rate=48000:amplitude={noise_amplitude}[noise];"
            f"[speech][noise]amix=inputs=2:duration=shortest:normalize=0,"
            f"alimiter=limit=0.90,aformat=sample_rates=48000:channel_layouts=stereo[aout]"
        )
        subprocess.run(
            [
                ffmpeg_bin, "-y", "-v", "error",
                *inputs,
                "-filter_complex", fc,
                "-map", "[aout]",
                "-c:a", "pcm_s16le",
                str(mixed_wav),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
        audio_info = probe_media(mixed_wav)
        total_dur = max(2.0, audio_info["duration_s"])
        half = total_dur / 2.0

        # Mux onto a 2-scene 640x360 video
        v_fc = (
            f"color=c=#1e3a5f:s=640x360:d={half:.2f}:r=30,drawbox=x='mod(t*90,580)':y=60:w=60:h=60:color=white@0.6:t=fill[v0];"
            f"color=c=#3b1f47:s=640x360:d={half:.2f}:r=30,drawbox=x='mod(t*110,580)':y=140:w=60:h=60:color=cyan@0.6:t=fill[v1];"
            f"[v0][v1]concat=n=2:v=1:a=0[vout]"
        )
        subprocess.run(
            [
                ffmpeg_bin, "-y", "-v", "error",
                "-i", str(mixed_wav),
                "-filter_complex", v_fc,
                "-map", "[vout]", "-map", "0:a",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "128k",
                "-t", f"{total_dur:.2f}",
                str(out_mp4),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
        mixed_wav.unlink(missing_ok=True)
        return out_mp4, total_dur
    finally:
        for w in wav_files:
            w.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Gate Implementations
# ---------------------------------------------------------------------------


def _build_local_pipeline(cache_dir: Path) -> MontaPipeline:
    media = FFmpegMediaBackend()
    memory = InMemoryNarrativeStore()
    prefs = InMemoryPreferenceStore()
    validator = TimelineValidator(DEFAULT_LIBRARY)
    return MontaPipeline(
        intent_engine=IntentEngine(llm=None),
        composer=ContextComposer(
            memory=memory,
            preferences=prefs,
            learner=NarrativeLearner(memory),
            pattern_ids=DEFAULT_LIBRARY.ids,
        ),
        media=media,
        team=VideoIntelligenceTeam(
            media=media,
            vision=None,
            cache=FileIntelligenceCache(cache_dir),
            keyframe_count=3,
            keyframe_width=320,
        ),
        architect=StoryArchitect(library=DEFAULT_LIBRARY, validator=validator, refiner=None),
        validator=validator,
        judge=HeuristicStoryJudge(),
    )


async def gate_e2e_pipeline_cold_start(work_dir: Path) -> GateResult:
    """Gate 1: End-to-end real-media pipeline + 2 independent empty-cache cold starts."""
    t0 = time.perf_counter()
    try:
        voice1, voice2 = discover_say_voices()
        clip_dir = work_dir / "e2e_clips"
        clip_dir.mkdir(parents=True, exist_ok=True)

        clip1 = synthesize_multiscene_spoken_clip(
            clip_dir / "scene_intro.mp4",
            duration_s=5.0,
            colors=("#1d4ed8", "#0ea5e9"),
            speech_text="Sunrise over the quiet mountain valley.",
            voice=voice1,
        )
        clip2 = synthesize_multiscene_spoken_clip(
            clip_dir / "scene_build.mp4",
            duration_s=5.0,
            colors=("#d97706", "#f59e0b"),
            speech_text="Accelerating fast down the winding coastal road.",
            voice=voice2,
        )
        clip3 = synthesize_multiscene_spoken_clip(
            clip_dir / "scene_climax.mp4",
            duration_s=5.0,
            colors=("#b91c1c", "#ef4444"),
            speech_text="Reaching the summit with an unforgettable victory view.",
            voice=voice1,
        )
        clips = [
            ClipSource(clip_id="c_intro", path=str(clip1)),
            ClipSource(clip_id="c_build", path=str(clip2)),
            ClipSource(clip_id="c_climax", path=str(clip3)),
        ]
        prompt = "Create a 10s fast cinematic travel reel for instagram. Start calm, finish epic and energetic."

        runs: list[dict[str, Any]] = []
        for run_idx in (1, 2):
            cache_dir = work_dir / f"empty_cache_{run_idx}"
            cache_dir.mkdir(parents=True, exist_ok=True)
            assert not any(cache_dir.iterdir()), f"Cache dir {cache_dir} must start empty"

            pipeline = _build_local_pipeline(cache_dir)
            result = await pipeline.run(
                project_id=f"acceptance_e2e_run_{run_idx}",
                user_id="acceptance_user",
                prompt=prompt,
                clips=clips,
            )
            assert result.intent is not None
            assert result.context_pack is not None
            assert len(result.context_pack.clip_intelligence) == 3
            assert all(
                not ci.provenance.cache_hit
                for ci in result.context_pack.clip_intelligence.values()
            ), "Cold-start run unexpectedly hit cache"
            assert result.story is not None
            assert len(result.story.timeline) >= 2
            assert result.story.total_duration_s > 0
            assert result.validation is not None and result.validation.passed

            timeline_ir = pipeline.generate_timeline_ir(result.story, result.context_pack)
            assert isinstance(timeline_ir, TimelineIR)
            assert len(timeline_ir.video_segments) == len(result.story.timeline)

            out_mp4 = work_dir / f"e2e_render_run_{run_idx}.mp4"
            render_res = await pipeline.render_story(
                story=result.story,
                pack=result.context_pack,
                output_path=str(out_mp4),
                timeline=timeline_ir,
            )
            assert render_res.success, f"Render failed on run {run_idx}: {render_res.error}"
            assert render_res.validation_passed
            assert out_mp4.is_file() and out_mp4.stat().st_size > 5000
            verify_full_decode(out_mp4)
            probed = probe_media(out_mp4)
            assert probed["has_video"] and probed["has_audio"]
            assert probed["video_codec"] in ("h264", "avc1")
            assert probed["audio_codec"] == "aac"

            runs.append({
                "story_pattern": result.story.story_pattern,
                "cut_clip_ids": [c.clip_id for c in result.story.timeline],
                "planned_duration_s": round(result.story.total_duration_s, 3),
                "rendered_duration_s": round(probed["duration_s"], 3),
                "width": probed["width"],
                "height": probed["height"],
                "cache_files_written": len(list(cache_dir.glob("*.json"))),
            })

        # Cold-start repeatability assertions
        r1, r2 = runs[0], runs[1]
        assert r1["story_pattern"] == r2["story_pattern"], f"Story pattern mismatch: {r1} vs {r2}"
        assert r1["cut_clip_ids"] == r2["cut_clip_ids"], f"Cut order mismatch: {r1} vs {r2}"
        assert abs(r1["planned_duration_s"] - r2["planned_duration_s"]) <= 0.01
        assert abs(r1["rendered_duration_s"] - r2["rendered_duration_s"]) <= 0.15
        assert (r1["width"], r1["height"]) == (r2["width"], r2["height"])

        return GateResult(
            name="e2e_pipeline_cold_start_repeatability",
            passed=True,
            duration_s=round(time.perf_counter() - t0, 3),
            metrics={"run_1": r1, "run_2": r2, "repeatable": True},
        )
    except Exception as exc:
        return GateResult(
            name="e2e_pipeline_cold_start_repeatability",
            passed=False,
            duration_s=round(time.perf_counter() - t0, 3),
            error=str(exc),
        )


async def gate_multispeaker_whisper_captions(work_dir: Path) -> GateResult:
    """Gate 2: Multi-speaker noisy-footage Whisper base + word-aligned SRT/ASS + burn-in."""
    t0 = time.perf_counter()
    try:
        voice1, voice2 = discover_say_voices()
        cap_dir = work_dir / "captions_gate"
        cap_dir.mkdir(parents=True, exist_ok=True)

        speaker_lines = [
            (voice1, "Welcome to Monta video editor studio."),
            (voice2, "Today we build fast cinematic travel stories."),
        ]
        raw_mp4, dur = synthesize_multispeaker_noisy_video(
            cap_dir / "multispeaker_noisy.mp4",
            speaker_lines=speaker_lines,
            noise_amplitude=0.012,
        )

        transcriber = WhisperTranscriber(model_size="base")
        model_file = transcriber.available_model_path()
        transcript = await transcriber.transcribe_video(str(raw_mp4), language="en")

        full_text = transcript["text"]
        segments = transcript["segments"]
        assert full_text and len(segments) >= 1, "Whisper produced empty transcript"
        assert transcript["language"] == "en"

        # Check multi-speaker keyword recall
        norm_text = re.sub(r"[^a-z0-9\s]", " ", full_text.lower())
        spk1_keywords = ["welcome", "video", "editor", "studio"]
        spk2_keywords = ["today", "build", "fast", "cinematic", "travel", "stories"]
        spk1_hits = [w for w in spk1_keywords if w in norm_text]
        spk2_hits = [w for w in spk2_keywords if w in norm_text]
        total_recall = (len(spk1_hits) + len(spk2_hits)) / (len(spk1_keywords) + len(spk2_keywords))
        assert len(spk1_hits) >= 2, f"Speaker 1 recall too low: hits={spk1_hits}, text='{full_text}'"
        assert len(spk2_hits) >= 3, f"Speaker 2 recall too low: hits={spk2_hits}, text='{full_text}'"
        assert total_recall >= 0.6, f"Overall keyword recall {total_recall:.2f} < 0.60: '{full_text}'"

        # Word-aligned timestamps check
        all_words = [w for seg in segments for w in seg.get("words", [])]
        assert len(all_words) >= 6, f"Expected >= 6 word-aligned tokens, got {len(all_words)}"
        for w in all_words:
            assert w["start"] >= 0.0 and w["end"] > w["start"]
            assert w["end"] <= dur + 1.0

        # SRT generation
        srt_text = CaptionGenerator.to_srt(segments)
        assert "-->" in srt_text
        assert srt_text.count("-->") == len(segments)

        # ASS generation (Nike style)
        ass_text = CaptionGenerator.to_ass(segments, style=CaptionStyle.NIKE, play_res_x=640, play_res_y=360)
        assert "[Script Info]" in ass_text
        assert "[V4+ Styles]" in ass_text
        assert "[Events]" in ass_text
        assert ass_text.count("Dialogue:") == len(segments)

        # Burn captions into video with CaptionEngine
        burn_tmp = cap_dir / "burn_tmp"
        burn_tmp.mkdir(parents=True, exist_ok=True)
        engine = CaptionEngine(temp_dir=str(burn_tmp))
        burned_mp4 = cap_dir / "captioned_burned.mp4"
        result_path = await engine.burn_captions(
            video_path=str(raw_mp4),
            captions=segments,
            output_path=str(burned_mp4),
            style=CaptionStyle.NIKE,
            width=640,
            height=360,
        )
        assert Path(result_path).is_file()
        verify_full_decode(result_path)
        burned_info = probe_media(result_path)
        assert burned_info["has_video"] and burned_info["has_audio"]
        assert abs(burned_info["duration_s"] - dur) <= 0.5

        # Visual verification: extract mid-caption frame before vs after burn-in and verify pixels changed
        from PIL import Image, ImageChops

        mid_t = (segments[0]["start"] + segments[0]["end"]) / 2.0
        before_png = extract_frame_png(raw_mp4, mid_t, cap_dir / "before.png")
        after_png = extract_frame_png(burned_mp4, mid_t, cap_dir / "after.png")
        with Image.open(before_png).convert("RGB") as im1, Image.open(after_png).convert("RGB") as im2:
            diff_bbox = ImageChops.difference(im1, im2).getbbox()
        assert diff_bbox is not None, "Burned caption video frame is identical to raw video frame"

        return GateResult(
            name="multispeaker_whisper_captions_burnin",
            passed=True,
            duration_s=round(time.perf_counter() - t0, 3),
            metrics={
                "whisper_model": str(model_file.name),
                "voices": [voice1, voice2],
                "transcript": full_text,
                "segments": len(segments),
                "word_timestamps": len(all_words),
                "speaker1_hits": spk1_hits,
                "speaker2_hits": spk2_hits,
                "keyword_recall": round(total_recall, 3),
                "burned_duration_s": round(burned_info["duration_s"], 3),
                "caption_diff_bbox": list(diff_bbox),
            },
        )
    except Exception as exc:
        return GateResult(
            name="multispeaker_whisper_captions_burnin",
            passed=False,
            duration_s=round(time.perf_counter() - t0, 3),
            error=str(exc),
        )


async def gate_tts_voiceover(work_dir: Path) -> GateResult:
    """Gate 3: TTS Voiceover — real speech, 48kHz stereo, peak < 0 dBFS, video-syncable."""
    t0 = time.perf_counter()
    try:
        vo_dir = work_dir / "tts_gate"
        vo_dir.mkdir(parents=True, exist_ok=True)
        vg = VoiceoverGenerator(output_dir=str(vo_dir))

        wav_path = await vg.generate(
            "Monta brings studio grade narration to every creator edit.",
            voice="default",
            emotion="dramatic",
            output_format="wav",
        )
        info = probe_media(wav_path)
        levels = measure_audio_levels(wav_path)

        assert info["duration_s"] > 0.5
        assert info["sample_rate"] == 48000
        assert info["channels"] == 2
        assert levels["max_volume_db"] < 0.0
        assert levels["mean_volume_db"] > -50.0

        # Prove syncability to video via real FFmpeg mux
        ffmpeg_bin = _require_tool("ffmpeg")
        synced_mp4 = vo_dir / "synced_voiceover.mp4"
        subprocess.run(
            [
                ffmpeg_bin, "-y", "-v", "error",
                "-f", "lavfi", "-i", f"color=c=navy:s=640x360:d={info['duration_s']:.3f}:r=30",
                "-i", str(wav_path),
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "192k",
                "-shortest",
                str(synced_mp4),
            ],
            check=True,
            capture_output=True,
            timeout=45,
        )
        verify_full_decode(synced_mp4)
        mux_info = probe_media(synced_mp4)
        skew_s = abs(mux_info["video_duration_s"] - mux_info["audio_duration_s"])
        assert mux_info["has_video"] and mux_info["has_audio"]
        assert skew_s <= 0.15, f"A/V sync skew too high: {skew_s:.3f}s"

        return GateResult(
            name="feature_tts_voiceover",
            passed=True,
            duration_s=round(time.perf_counter() - t0, 3),
            metrics={
                "duration_s": round(info["duration_s"], 3),
                "sample_rate": info["sample_rate"],
                "channels": info["channels"],
                "max_volume_db": levels["max_volume_db"],
                "mean_volume_db": levels["mean_volume_db"],
                "av_sync_skew_s": round(skew_s, 4),
            },
        )
    except Exception as exc:
        return GateResult(
            name="feature_tts_voiceover",
            passed=False,
            duration_s=round(time.perf_counter() - t0, 3),
            error=str(exc),
        )


async def gate_dj_remix(work_dir: Path) -> GateResult:
    """Gate 4: DJ Remix — real tempo adjustment, continuity, non-clipping, valid duration."""
    t0 = time.perf_counter()
    try:
        dj_dir = work_dir / "dj_gate"
        dj_dir.mkdir(parents=True, exist_ok=True)
        gen = MusicGenerator(output_dir=str(dj_dir))
        src = await gen.generate(mood="cinematic", duration=4.0)

        dj = DJRemix(output_dir=str(dj_dir))
        fast_out = await dj.remix(src, style="hype", bpm_target=160, source_bpm=120.0)
        slow_out = await dj.remix(src, style="lofi", bpm_target=90, source_bpm=120.0)

        fast_info = probe_media(fast_out)
        slow_info = probe_media(slow_out)
        fast_lvl = measure_audio_levels(fast_out)
        slow_lvl = measure_audio_levels(slow_out)
        fast_silences = count_long_silences(fast_out)
        slow_silences = count_long_silences(slow_out)

        assert fast_info["sample_rate"] == 48000 and fast_info["channels"] == 2
        assert slow_info["sample_rate"] == 48000 and slow_info["channels"] == 2
        assert fast_info["duration_s"] > 2.0 and slow_info["duration_s"] > 4.0
        assert fast_info["duration_s"] < slow_info["duration_s"]
        assert fast_lvl["max_volume_db"] < 0.0 and slow_lvl["max_volume_db"] < 0.0
        assert fast_lvl["mean_volume_db"] > -45.0 and slow_lvl["mean_volume_db"] > -45.0
        assert fast_silences == 0 and slow_silences == 0

        return GateResult(
            name="feature_dj_remix",
            passed=True,
            duration_s=round(time.perf_counter() - t0, 3),
            metrics={
                "fast_duration_s": round(fast_info["duration_s"], 3),
                "slow_duration_s": round(slow_info["duration_s"], 3),
                "fast_peak_db": fast_lvl["max_volume_db"],
                "slow_peak_db": slow_lvl["max_volume_db"],
                "silence_dropouts": fast_silences + slow_silences,
            },
        )
    except Exception as exc:
        return GateResult(
            name="feature_dj_remix",
            passed=False,
            duration_s=round(time.perf_counter() - t0, 3),
            error=str(exc),
        )


async def gate_mashup(work_dir: Path) -> GateResult:
    """Gate 5: Mashup — real 2-track synchronized blend & crossfade, non-clipping, valid duration."""
    t0 = time.perf_counter()
    try:
        m_dir = work_dir / "mashup_gate"
        m_dir.mkdir(parents=True, exist_ok=True)
        gen = MusicGenerator(output_dir=str(m_dir))
        t1 = await gen.generate(mood="cinematic", duration=3.0)
        t2 = await gen.generate(mood="hype", duration=3.0)

        engine = MashupEngine(output_dir=str(m_dir))
        blend_out = await engine.mashup([t1, t2], style="blend", target_bpm=120.0, track_bpms=[105.0, 135.0])
        cf_out = await engine.mashup([t1, t2], style="crossfade", crossfade_duration=1.0)

        blend_info = probe_media(blend_out)
        cf_info = probe_media(cf_out)
        blend_lvl = measure_audio_levels(blend_out)
        cf_lvl = measure_audio_levels(cf_out)

        assert blend_info["sample_rate"] == 48000 and blend_info["channels"] == 2
        assert cf_info["sample_rate"] == 48000 and cf_info["channels"] == 2
        assert blend_info["duration_s"] > 2.0
        assert abs(cf_info["duration_s"] - 5.0) <= 0.5
        assert blend_lvl["max_volume_db"] < 0.0 and cf_lvl["max_volume_db"] < 0.0
        assert blend_lvl["mean_volume_db"] > -45.0 and cf_lvl["mean_volume_db"] > -45.0

        return GateResult(
            name="feature_mashup",
            passed=True,
            duration_s=round(time.perf_counter() - t0, 3),
            metrics={
                "blend_duration_s": round(blend_info["duration_s"], 3),
                "crossfade_duration_s": round(cf_info["duration_s"], 3),
                "blend_peak_db": blend_lvl["max_volume_db"],
                "crossfade_peak_db": cf_lvl["max_volume_db"],
            },
        )
    except Exception as exc:
        return GateResult(
            name="feature_mashup",
            passed=False,
            duration_s=round(time.perf_counter() - t0, 3),
            error=str(exc),
        )


async def gate_beat_extension(work_dir: Path) -> GateResult:
    """Gate 6: Beat Extension — seamless loop to exact target duration (±0.15s), zero clipping."""
    t0 = time.perf_counter()
    try:
        b_dir = work_dir / "beat_ext_gate"
        b_dir.mkdir(parents=True, exist_ok=True)
        gen = MusicGenerator(output_dir=str(b_dir))
        short_track = await gen.generate(mood="intense", duration=2.5)

        extender = BeatExtender(output_dir=str(b_dir))
        target_ext = 7.5
        target_trim = 1.5
        extended = await extender.extend(short_track, target_duration=target_ext, crossfade_duration=0.6)
        trimmed = await extender.extend(short_track, target_duration=target_trim)

        ext_info = probe_media(extended)
        trim_info = probe_media(trimmed)
        ext_lvl = measure_audio_levels(extended)
        trim_lvl = measure_audio_levels(trimmed)

        ext_err = abs(ext_info["duration_s"] - target_ext)
        trim_err = abs(trim_info["duration_s"] - target_trim)
        assert ext_info["sample_rate"] == 48000 and ext_info["channels"] == 2
        assert ext_err <= 0.15, f"Extended duration error {ext_err:.3f}s > 0.15s"
        assert trim_err <= 0.15, f"Trimmed duration error {trim_err:.3f}s > 0.15s"
        assert ext_lvl["max_volume_db"] < 0.0 and trim_lvl["max_volume_db"] < 0.0
        assert count_long_silences(extended) == 0

        return GateResult(
            name="feature_beat_extension",
            passed=True,
            duration_s=round(time.perf_counter() - t0, 3),
            metrics={
                "target_duration_s": target_ext,
                "actual_duration_s": round(ext_info["duration_s"], 4),
                "duration_error_s": round(ext_err, 4),
                "trim_error_s": round(trim_err, 4),
                "peak_db": ext_lvl["max_volume_db"],
            },
        )
    except Exception as exc:
        return GateResult(
            name="feature_beat_extension",
            passed=False,
            duration_s=round(time.perf_counter() - t0, 3),
            error=str(exc),
        )


async def gate_qdrant_semantic_memory(work_dir: Path) -> GateResult:
    """Gate 7: Qdrant Semantic Memory — persistent upsert, top-1 accuracy, tenant isolation."""
    t0 = time.perf_counter()
    try:
        persist_file = work_dir / "qdrant_persist" / "memory_store.json"
        gen = EmbeddingGenerator(dimension=384, use_transformer=False)

        writer = MontaQdrantClient(
            host="127.0.0.1",
            port=1,
            collection="acceptance_semantic_mem",
            force_fallback=True,
            persist_path=persist_file,
        )
        await writer.setup_collection(vector_size=384)

        docs = [
            ("alpha_wedding", "slow romantic Indian wedding highlight reel emotional bridal entry", {"tenant_id": "tenant_alpha", "genre": "wedding"}),
            ("alpha_fitness", "fast aggressive gym workout deadlift heavy bass motivation montage", {"tenant_id": "tenant_alpha", "genre": "fitness"}),
            ("alpha_travel", "cinematic mountain roadtrip sunrise drone aerial landscape vlog", {"tenant_id": "tenant_alpha", "genre": "travel"}),
            ("beta_wedding", "slow romantic Indian wedding highlight reel emotional bridal entry", {"tenant_id": "tenant_beta", "genre": "wedding"}),
            ("beta_sports", "high speed cricket stadium match highlight cheering crowd", {"tenant_id": "tenant_beta", "genre": "sports"}),
        ]
        for doc_id, text, payload in docs:
            vec = await gen.embed_text(text)
            await writer.store_embedding(doc_id, vec, payload)

        assert persist_file.is_file() and persist_file.stat().st_size > 500

        # Reload with a brand-new client instance to prove persistence across restarts
        reader = MontaQdrantClient(
            host="127.0.0.1",
            port=1,
            collection="acceptance_semantic_mem",
            force_fallback=True,
            persist_path=persist_file,
        )
        persisted_count = await reader.count()
        assert persisted_count == len(docs), f"Expected {len(docs)} persisted vectors, got {persisted_count}"

        # Top-1 retrieval accuracy + similarity margin over irrelevant docs within tenant_alpha
        queries = [
            ("romantic wedding bridal highlight slow", "alpha_wedding"),
            ("aggressive gym deadlift workout bass", "alpha_fitness"),
            ("mountain sunrise drone roadtrip travel", "alpha_travel"),
        ]
        margins: list[float] = []
        top1_correct = 0
        for q_text, expected_id in queries:
            q_vec = await gen.embed_text(q_text)
            hits = await reader.search_similar(q_vec, limit=5, payload_filter={"tenant_id": "tenant_alpha"})
            assert len(hits) == 3
            # Verify zero cross-tenant leakage
            assert all(h["payload"]["tenant_id"] == "tenant_alpha" for h in hits)
            if hits[0]["id"] == expected_id:
                top1_correct += 1
            margin = hits[0]["score"] - hits[-1]["score"]
            assert margin > 0.20, f"Low retrieval margin {margin:.3f} for query '{q_text}'"
            margins.append(round(margin, 4))

        # Verify tenant_beta isolation (cannot see tenant_alpha docs)
        beta_q = await gen.embed_text("aggressive gym deadlift workout bass")
        beta_hits = await reader.search_similar(beta_q, limit=5, payload_filter={"tenant_id": "tenant_beta"})
        assert len(beta_hits) == 2
        assert all(h["payload"]["tenant_id"] == "tenant_beta" for h in beta_hits)
        assert not any(h["id"].startswith("alpha_") for h in beta_hits)

        accuracy = top1_correct / len(queries)
        assert accuracy == 1.0

        return GateResult(
            name="feature_qdrant_semantic_memory",
            passed=True,
            duration_s=round(time.perf_counter() - t0, 3),
            metrics={
                "persisted_vectors": persisted_count,
                "top1_accuracy": accuracy,
                "retrieval_margins": margins,
                "tenant_isolation_verified": True,
            },
        )
    except Exception as exc:
        return GateResult(
            name="feature_qdrant_semantic_memory",
            passed=False,
            duration_s=round(time.perf_counter() - t0, 3),
            error=str(exc),
        )


INDIAN_MULTICLAUSE_CASES: list[dict[str, Any]] = [
    {
        "lang": "hi",
        "name": "Hindi",
        "prompt": "शादी का वीडियो 30s, शुरुआत धीरे शांत, आखिर तेज़ जोश",
        "genre": "wedding",
        "pace": "fast",
        "emotion": "energetic",
        "duration_s": 30.0,
    },
    {
        "lang": "te",
        "name": "Telugu",
        "prompt": "పెళ్లి వీడియో 25s, మొదట మెల్లగా ప్రేమగా, చివర వేగంగా మాస్",
        "genre": "wedding",
        "pace": "fast",
        "emotion": "energetic",
        "duration_s": 25.0,
    },
    {
        "lang": "ta",
        "name": "Tamil",
        "prompt": "கல்யாணம் வீடியோ 20s, ஆரம்பம் மெதுவாக உணர்ச்சிபூர்வமான, கடைசி வேகமாக மாஸ்",
        "genre": "wedding",
        "pace": "fast",
        "emotion": "energetic",
        "duration_s": 20.0,
    },
    {
        "lang": "kn",
        "name": "Kannada",
        "prompt": "ಪ್ರವಾಸ ವಿಡಿಯೋ 30s, ಮೊದಲು ನಿಧಾನವಾಗಿ ಶಾಂತ, ಕೊನೆ ವೇಗವಾಗಿ ಮಾಸ್",
        "genre": "travel",
        "pace": "fast",
        "emotion": "energetic",
        "duration_s": 30.0,
    },
    {
        "lang": "ml",
        "name": "Malayalam",
        "prompt": "യാത്ര വീഡിയോ 25s, തുടക്കം പതുക്കെ ശാന്തം, അവസാനം വേഗത്തിൽ മാസ്സ്",
        "genre": "travel",
        "pace": "fast",
        "emotion": "energetic",
        "duration_s": 25.0,
    },
    {
        "lang": "mr",
        "name": "Marathi",
        "prompt": "लग्न व्हिडिओ 30s, सुरुवात हळू आणि भावनिक, शेवट वेगवान कडक",
        "genre": "wedding",
        "pace": "fast",
        "emotion": "energetic",
        "duration_s": 30.0,
    },
    {
        "lang": "bn",
        "name": "Bengali",
        "prompt": "ভ্রমণ ভিডিও 20s, শুরু ধীরে শান্ত, শেষ দ্রুত ফাটাফাটি",
        "genre": "travel",
        "pace": "fast",
        "emotion": "energetic",
        "duration_s": 20.0,
    },
    {
        "lang": "gu",
        "name": "Gujarati",
        "prompt": "વ્યાયામ વિડિયો 15s, શરૂઆત ધીમે શાંત, અંત ઝડપી ધમાકેદાર",
        "genre": "fitness",
        "pace": "fast",
        "emotion": "energetic",
        "duration_s": 15.0,
    },
    {
        "lang": "pa",
        "name": "Punjabi",
        "prompt": "ਵਿਆਹ ਦਾ ਵੀਡੀਓ 30s, ਸ਼ੁਰੂ ਹੌਲੀ ਪਿਆਰ, ਅੰਤ ਤੇਜ਼ ਬੱਲੇ",
        "genre": "wedding",
        "pace": "fast",
        "emotion": "energetic",
        "duration_s": 30.0,
    },
]


async def gate_indian_languages_multiclause() -> GateResult:
    """Gate 8: 9 Indian languages full multi-clause intent understanding (genre+pace+emotion+duration+arc)."""
    t0 = time.perf_counter()
    try:
        extractor = LexicalIntentExtractor()
        per_lang: dict[str, Any] = {}
        for case in INDIAN_MULTICLAUSE_CASES:
            prompt = case["prompt"]
            langs = detect_languages(prompt)
            assert case["lang"] in langs, f"{case['name']}: expected '{case['lang']}' in {langs}"

            analysis = extractor.extract(prompt)
            assert analysis.genre.value.value == case["genre"], (
                f"{case['name']} genre mismatch: got {analysis.genre.value.value}, expected {case['genre']}"
            )
            assert analysis.pace.value.value == case["pace"], (
                f"{case['name']} pace mismatch: got {analysis.pace.value.value}, expected {case['pace']}"
            )
            assert analysis.emotion.value.value == case["emotion"], (
                f"{case['name']} emotion mismatch: got {analysis.emotion.value.value}, expected {case['emotion']}"
            )
            assert analysis.target_duration_s is not None and not analysis.target_duration_s.is_default, (
                f"{case['name']} failed to extract explicit duration"
            )
            assert analysis.target_duration_s.value == case["duration_s"], (
                f"{case['name']} duration mismatch: got {analysis.target_duration_s.value}"
            )
            arc_sections = {beat.section for beat in analysis.pacing_arc}
            assert {"start", "end"}.issubset(arc_sections), (
                f"{case['name']} missing start/end arc beats: {analysis.pacing_arc}"
            )
            start_beat = next(b for b in analysis.pacing_arc if b.section == "start")
            end_beat = next(b for b in analysis.pacing_arc if b.section == "end")
            assert start_beat.pace is not None and start_beat.pace.value == "slow", (
                f"{case['name']} start beat pace != slow: {start_beat}"
            )
            assert end_beat.pace is not None and end_beat.pace.value == "fast", (
                f"{case['name']} end beat pace != fast: {end_beat}"
            )
            assert start_beat.emotion is not None and end_beat.emotion is not None, (
                f"{case['name']} arc beats missing emotion: start={start_beat}, end={end_beat}"
            )
            per_lang[case["lang"]] = {
                "genre": analysis.genre.value.value,
                "pace": analysis.pace.value.value,
                "emotion": analysis.emotion.value.value,
                "duration_s": analysis.target_duration_s.value,
                "arc": [
                    {
                        "section": b.section,
                        "pace": b.pace.value if b.pace else None,
                        "emotion": b.emotion.value if b.emotion else None,
                    }
                    for b in analysis.pacing_arc
                ],
            }

        assert len(per_lang) == 9
        return GateResult(
            name="feature_indian_languages_9_multiclause",
            passed=True,
            duration_s=round(time.perf_counter() - t0, 3),
            metrics={"languages_verified": len(per_lang), "results": per_lang},
        )
    except Exception as exc:
        return GateResult(
            name="feature_indian_languages_9_multiclause",
            passed=False,
            duration_s=round(time.perf_counter() - t0, 3),
            error=str(exc),
        )


# ---------------------------------------------------------------------------
# Benchmark Runner
# ---------------------------------------------------------------------------


async def run_acceptance_benchmark(work_dir: Path | None = None) -> AcceptanceReport:
    """Execute all real-world acceptance gates and return a structured report."""
    t0 = time.perf_counter()
    owned_tmp = None
    if work_dir is None:
        owned_tmp = tempfile.TemporaryDirectory(prefix="monta_acceptance_")
        root = Path(owned_tmp.name)
    else:
        root = Path(work_dir)
        root.mkdir(parents=True, exist_ok=True)

    try:
        gates = [
            await gate_e2e_pipeline_cold_start(root),
            await gate_multispeaker_whisper_captions(root),
            await gate_tts_voiceover(root),
            await gate_dj_remix(root),
            await gate_mashup(root),
            await gate_beat_extension(root),
            await gate_qdrant_semantic_memory(root),
            await gate_indian_languages_multiclause(),
        ]
    finally:
        if owned_tmp is not None:
            owned_tmp.cleanup()

    passed_count = sum(1 for g in gates if g.passed)
    return AcceptanceReport(
        passed=(passed_count == len(gates)),
        total_gates=len(gates),
        passed_gates=passed_count,
        total_duration_s=round(time.perf_counter() - t0, 3),
        gates=gates,
    )


def main() -> int:
    report = asyncio.run(run_acceptance_benchmark())
    print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
