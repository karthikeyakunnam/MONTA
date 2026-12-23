"""
MONTA Audio — Mashup Engine
==============================
Combines multiple audio tracks into a tempo-aligned mashup using FFmpeg:
  - ``blend`` / ``overlay``: layered multi-track mix with EQ separation so
    bass frequencies don't clash.
  - ``crossfade`` / ``medley``: sequential tracks joined with smooth
    ``acrossfade`` transitions.
  - ``drop``: sequential crossfade with tighter transition and bass boost
    on incoming tracks.
"""

import asyncio
import json
import logging
import tempfile
import uuid
from pathlib import Path
from typing import Optional, Sequence

from services.audio_studio.dj_remix import build_atempo_chain

logger = logging.getLogger("monta.audio.mashup")


async def _probe_duration(ffprobe_bin: str, path: str) -> float:
    """Return audio duration in seconds via ffprobe."""
    proc = await asyncio.create_subprocess_exec(
        ffprobe_bin,
        "-v", "quiet",
        "-print_format", "json",
        "-show_format",
        str(path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {path}: {stderr.decode(errors='replace').strip()}")
    data = json.loads(stdout.decode())
    return float(data.get("format", {}).get("duration", 0.0))


class MashupEngine:
    """Combine multiple audio tracks into a tempo-aligned crossfade or blend mashup."""

    def __init__(
        self,
        ffmpeg_bin: str = "ffmpeg",
        ffprobe_bin: str = "ffprobe",
        output_dir: Optional[str] = None,
    ):
        self.ffmpeg_bin = ffmpeg_bin
        self.ffprobe_bin = ffprobe_bin
        self.output_dir = output_dir or tempfile.gettempdir()

    async def mashup(
        self,
        tracks: Sequence[str],
        style: str = "blend",
        crossfade_duration: float = 1.5,
        target_bpm: Optional[float] = None,
        track_bpms: Optional[Sequence[float]] = None,
        output_path: Optional[str] = None,
    ) -> str:
        """Combine multiple audio tracks with tempo alignment and blending/crossfading.

        Args:
            tracks: List of input audio file paths (1 or more).
            style: Mashup mode ('blend', 'crossfade', 'medley', 'drop').
            crossfade_duration: Overlap duration in seconds for crossfade/medley/drop modes.
            target_bpm: Optional target BPM to tempo-align all tracks to.
            track_bpms: Optional per-track source BPMs (defaults to 120.0 per track).
            output_path: Optional output file path (.m4a, .wav, .mp3).

        Returns:
            Absolute path to the rendered mashup audio file.
        """
        track_list = list(tracks)
        if not track_list:
            raise ValueError("Mashup requires at least one audio track")

        for t in track_list:
            if not Path(t).exists():
                raise FileNotFoundError(f"Mashup track not found: {t}")

        durations = [await _probe_duration(self.ffprobe_bin, t) for t in track_list]
        mode = (style or "blend").lower().replace("-", "_").replace(" ", "_")

        if output_path:
            out_path = str(Path(output_path).resolve())
            ext = Path(out_path).suffix.lower().lstrip(".")
        else:
            Path(self.output_dir).mkdir(parents=True, exist_ok=True)
            ext = "m4a"
            out_path = str(Path(self.output_dir) / f"mashup_{mode}_{uuid.uuid4().hex[:8]}.{ext}")

        codec_args = {
            "wav": ["-c:a", "pcm_s16le"],
            "mp3": ["-c:a", "libmp3lame", "-b:a", "192k"],
            "m4a": ["-c:a", "aac", "-b:a", "192k"],
        }.get(ext, ["-c:a", "aac", "-b:a", "192k"])

        # Per-input preprocessing (format + optional tempo alignment)
        filter_parts: list[str] = []
        adj_durations: list[float] = []
        for idx, dur in enumerate(durations):
            chain = ["aformat=sample_rates=48000:channel_layouts=stereo"]
            speed = 1.0
            if target_bpm is not None and target_bpm > 0:
                src_bpm = float(track_bpms[idx]) if (track_bpms and idx < len(track_bpms)) else 120.0
                speed = float(target_bpm) / max(30.0, src_bpm)
                chain.extend(build_atempo_chain(speed))
            adj_durations.append(dur / max(0.25, speed))

            if mode in ("blend", "overlay", "layer") and len(track_list) > 1:
                # Carve bass slightly on upper layers so tracks blend cleanly
                if idx > 0:
                    chain.append("highpass=f=180")
            elif mode == "drop" and idx > 0:
                chain.append("equalizer=f=65:t=q:w=1.2:g=4")

            filter_parts.append(f"[{idx}:a]{','.join(chain)}[t{idx}]")

        if len(track_list) == 1:
            filter_parts.append(
                "[t0]alimiter=limit=0.90:attack=5:release=50,"
                "aformat=sample_rates=48000:channel_layouts=stereo[out]"
            )
        elif mode in ("crossfade", "medley", "transition", "sequential", "drop"):
            min_dur = min(adj_durations)
            base_cf = min(float(crossfade_duration), 0.8) if mode == "drop" else float(crossfade_duration)
            cf = max(0.1, min(base_cf, min_dur * 0.4))
            prev_label = "t0"
            for idx in range(1, len(track_list)):
                next_label = f"cf{idx}"
                filter_parts.append(f"[{prev_label}][t{idx}]acrossfade=d={cf:.3f}:c1=tri:c2=tri[{next_label}]")
                prev_label = next_label
            filter_parts.append(
                f"[{prev_label}]volume=0.90,alimiter=limit=0.90:attack=5:release=50,"
                "aformat=sample_rates=48000:channel_layouts=stereo[out]"
            )
        else:
            # Blend / overlay mode
            inputs_str = "".join(f"[t{i}]" for i in range(len(track_list)))
            filter_parts.append(
                f"{inputs_str}amix=inputs={len(track_list)}:duration=longest:dropout_transition=2:normalize=1,"
                "volume=0.90,alimiter=limit=0.90:attack=5:release=50,"
                "aformat=sample_rates=48000:channel_layouts=stereo[out]"
            )

        cmd = [self.ffmpeg_bin, "-y", "-v", "error"]
        for t in track_list:
            cmd.extend(["-i", str(t)])
        cmd.extend([
            "-filter_complex", ";".join(filter_parts),
            "-map", "[out]",
            *codec_args,
            out_path,
        ])

        logger.info("Creating %s mashup of %d tracks -> %s", mode, len(track_list), out_path)
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError(f"FFmpeg mashup failed: {stderr.decode(errors='replace').strip()}")

        return out_path
