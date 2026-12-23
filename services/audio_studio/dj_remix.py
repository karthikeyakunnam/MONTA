"""
MONTA Audio — DJ Remix Engine
================================
Applies real FFmpeg DJ-style remixing to existing audio tracks:
  - Tempo adjustment (chained ``atempo`` supporting wide BPM ranges)
  - Style-driven EQ (bass boost, sub punch, lo-fi rolloff, club sheen)
  - Spatial & rhythmic FX (echo, chorus, flanger, beat-loop intro)
  - Peak limiting and 48 kHz stereo output (< 0 dBFS, no clipping)
"""

import asyncio
import logging
import tempfile
import uuid
from pathlib import Path
from typing import Optional

logger = logging.getLogger("monta.audio.dj_remix")

_REMIX_STYLES: dict[str, dict] = {
    "club": {
        "default_tempo": 1.08,
        "filters": [
            "equalizer=f=60:t=q:w=1.2:g=5",
            "equalizer=f=10000:t=q:w=1.0:g=3",
            "aecho=0.8:0.85:120:0.25",
        ],
    },
    "hype": {
        "default_tempo": 1.12,
        "filters": [
            "equalizer=f=65:t=q:w=1.1:g=6",
            "equalizer=f=3500:t=q:w=1.2:g=2.5",
            "aecho=0.8:0.88:90:0.30",
        ],
    },
    "trap": {
        "default_tempo": 1.05,
        "filters": [
            "equalizer=f=55:t=q:w=1.0:g=7",
            "highpass=f=30",
            "aecho=0.8:0.82:150:0.25",
        ],
    },
    "bass_boost": {
        "default_tempo": 1.0,
        "filters": [
            "equalizer=f=60:t=q:w=1.2:g=8",
            "equalizer=f=120:t=q:w=1.2:g=4",
        ],
    },
    "lofi": {
        "default_tempo": 0.90,
        "filters": [
            "lowpass=f=3200",
            "highpass=f=120",
            "chorus=0.7:0.9:50:0.35:0.25:1.5",
            "aecho=0.8:0.88:180:0.20",
        ],
    },
    "lo_fi": {
        "default_tempo": 0.90,
        "filters": [
            "lowpass=f=3200",
            "highpass=f=120",
            "chorus=0.7:0.9:50:0.35:0.25:1.5",
            "aecho=0.8:0.88:180:0.20",
        ],
    },
    "chopped": {
        "default_tempo": 0.82,
        "filters": [
            "equalizer=f=70:t=q:w=1.2:g=5",
            "aecho=0.8:0.90:220:0.35",
        ],
    },
    "ambient": {
        "default_tempo": 0.92,
        "filters": [
            "lowpass=f=5000",
            "chorus=0.8:0.9:60:0.4:0.25:2",
            "aecho=0.8:0.90:250:0.40",
        ],
    },
    "echo": {
        "default_tempo": 1.0,
        "filters": [
            "aecho=0.8:0.88:160|320:0.35|0.20",
        ],
    },
    "default": {
        "default_tempo": 1.05,
        "filters": [
            "equalizer=f=65:t=q:w=1.2:g=4",
            "aecho=0.8:0.85:120:0.22",
        ],
    },
}


def build_atempo_chain(speed_factor: float) -> list[str]:
    """Decompose any positive speed factor into valid FFmpeg ``atempo`` stages in [0.5, 2.0]."""
    factor = max(0.25, min(4.0, float(speed_factor)))
    if abs(factor - 1.0) < 0.005:
        return []
    stages: list[str] = []
    remaining = factor
    while remaining > 2.0:
        stages.append("atempo=2.0")
        remaining /= 2.0
    while remaining < 0.5:
        stages.append("atempo=0.5")
        remaining /= 0.5
    if abs(remaining - 1.0) >= 0.005:
        stages.append(f"atempo={remaining:.4f}")
    return stages


class DJRemix:
    """Apply DJ-style tempo, beat-loop, EQ, and echo FX remixing via FFmpeg."""

    def __init__(self, ffmpeg_bin: str = "ffmpeg", output_dir: Optional[str] = None):
        self.ffmpeg_bin = ffmpeg_bin
        self.output_dir = output_dir or tempfile.gettempdir()

    async def remix(
        self,
        track_path: str,
        style: str = "club",
        bpm_target: Optional[int] = None,
        source_bpm: float = 120.0,
        loop_count: int = 0,
        output_path: Optional[str] = None,
    ) -> str:
        """Apply DJ-style remix to an audio track.

        Args:
            track_path: Path to existing input audio file.
            style: Remix preset ('club', 'hype', 'trap', 'lofi', 'chopped', 'bass_boost', 'echo', 'ambient').
            bpm_target: Optional target BPM (computes tempo ratio relative to source_bpm).
            source_bpm: Estimated source BPM when bpm_target is set (default 120).
            loop_count: Optional number of extra beat-loop repeats (0 = no extra loop).
            output_path: Optional output file path (.m4a, .wav, .mp3).

        Returns:
            Absolute path to the remixed audio file.
        """
        src = Path(track_path)
        if not src.exists():
            raise FileNotFoundError(f"Track not found for DJ remix: {track_path}")

        key = (style or "default").lower().replace("-", "_").replace(" ", "_")
        preset = _REMIX_STYLES.get(key, _REMIX_STYLES["default"])

        if bpm_target is not None and bpm_target > 0:
            speed_factor = float(bpm_target) / max(30.0, float(source_bpm))
        else:
            speed_factor = float(preset["default_tempo"])

        filters: list[str] = []
        if loop_count > 0:
            filters.append(f"aloop=loop={int(loop_count)}:size=2e9")
        filters.extend(build_atempo_chain(speed_factor))
        filters.extend(preset["filters"])
        filters.extend([
            "volume=0.88",
            "alimiter=limit=0.90:attack=5:release=50",
            "aformat=sample_rates=48000:channel_layouts=stereo",
        ])

        if output_path:
            out_path = str(Path(output_path).resolve())
            ext = Path(out_path).suffix.lower().lstrip(".")
        else:
            Path(self.output_dir).mkdir(parents=True, exist_ok=True)
            ext = "m4a"
            out_path = str(Path(self.output_dir) / f"remix_{key}_{uuid.uuid4().hex[:8]}.{ext}")

        codec_args = {
            "wav": ["-c:a", "pcm_s16le"],
            "mp3": ["-c:a", "libmp3lame", "-b:a", "192k"],
            "m4a": ["-c:a", "aac", "-b:a", "192k"],
        }.get(ext, ["-c:a", "aac", "-b:a", "192k"])

        cmd = [
            self.ffmpeg_bin,
            "-y",
            "-v", "error",
            "-i", str(src),
            "-af", ",".join(filters),
            *codec_args,
            out_path,
        ]

        logger.info("Remixing %s (style=%s, speed=%.2fx) -> %s", src.name, key, speed_factor, out_path)
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError(f"FFmpeg DJ remix failed: {stderr.decode(errors='replace').strip()}")

        return out_path
