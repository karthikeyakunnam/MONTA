"""
MONTA Audio — Beat Extension
===============================
Seamlessly extends an audio track to a target duration using FFmpeg
``acrossfade`` / ``aloop`` looping with smooth end fade-out and peak limiting.
"""

import asyncio
import json
import logging
import math
import tempfile
import uuid
from pathlib import Path
from typing import Optional

logger = logging.getLogger("monta.audio.beat_extension")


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


class BeatExtender:
    """Extend audio tracks seamlessly to match target video duration."""

    def __init__(
        self,
        ffmpeg_bin: str = "ffmpeg",
        ffprobe_bin: str = "ffprobe",
        output_dir: Optional[str] = None,
    ):
        self.ffmpeg_bin = ffmpeg_bin
        self.ffprobe_bin = ffprobe_bin
        self.output_dir = output_dir or tempfile.gettempdir()

    async def extend(
        self,
        track_path: str,
        target_duration: float,
        crossfade_duration: float = 0.8,
        output_path: Optional[str] = None,
    ) -> str:
        """Seamlessly extend (or cleanly trim) a track to ``target_duration`` seconds.

        Args:
            track_path: Path to source audio file.
            target_duration: Desired output duration in seconds (> 0).
            crossfade_duration: Overlap duration in seconds between looped copies.
            output_path: Optional output file path (.m4a, .wav, .mp3).

        Returns:
            Absolute path to the extended audio file.
        """
        src = Path(track_path)
        if not src.exists():
            raise FileNotFoundError(f"Track not found for beat extension: {track_path}")

        target_dur = float(target_duration)
        if target_dur <= 0:
            raise ValueError(f"target_duration must be > 0, got {target_duration}")

        src_dur = await _probe_duration(self.ffprobe_bin, str(src))
        if src_dur <= 0:
            raise RuntimeError(f"Unable to determine positive duration for {track_path}")

        if output_path:
            out_path = str(Path(output_path).resolve())
            ext = Path(out_path).suffix.lower().lstrip(".")
        else:
            Path(self.output_dir).mkdir(parents=True, exist_ok=True)
            ext = "m4a"
            out_path = str(Path(self.output_dir) / f"extended_{int(target_dur)}s_{uuid.uuid4().hex[:8]}.{ext}")

        codec_args = {
            "wav": ["-c:a", "pcm_s16le"],
            "mp3": ["-c:a", "libmp3lame", "-b:a", "192k"],
            "m4a": ["-c:a", "aac", "-b:a", "192k"],
        }.get(ext, ["-c:a", "aac", "-b:a", "192k"])

        fade_out_d = min(0.5, target_dur * 0.15)
        fade_out_start = max(0.0, target_dur - fade_out_d)
        tail_chain = (
            f"atrim=0:{target_dur:.3f},asetpts=PTS-STARTPTS,"
            f"afade=t=out:st={fade_out_start:.3f}:d={fade_out_d:.3f},"
            "alimiter=limit=0.90:attack=5:release=50,"
            "aformat=sample_rates=48000:channel_layouts=stereo"
        )

        if src_dur >= target_dur - 0.05:
            # Source is already long enough — trim cleanly with fade-out
            filter_complex = f"[0:a]aformat=sample_rates=48000:channel_layouts=stereo,{tail_chain}[out]"
        else:
            cf = min(float(crossfade_duration), src_dur * 0.25)
            effective_step = max(0.1, src_dur - cf)
            copies = math.ceil((target_dur - cf) / effective_step) + 1

            if cf >= 0.05 and 2 <= copies <= 12:
                # Seamless crossfaded loop chain via asplit + acrossfade
                splits = "".join(f"[s{i}]" for i in range(copies))
                parts = [f"[0:a]aformat=sample_rates=48000:channel_layouts=stereo,asplit={copies}{splits}"]
                prev = "s0"
                for i in range(1, copies):
                    nxt = f"c{i}"
                    parts.append(f"[{prev}][s{i}]acrossfade=d={cf:.3f}:c1=tri:c2=tri[{nxt}]")
                    prev = nxt
                parts.append(f"[{prev}]{tail_chain}[out]")
                filter_complex = ";".join(parts)
            else:
                # Very short source or many repeats: use aloop + trim
                loops_needed = max(1, math.ceil(target_dur / src_dur))
                filter_complex = (
                    f"[0:a]aformat=sample_rates=48000:channel_layouts=stereo,"
                    f"aloop=loop={loops_needed}:size=2e9,{tail_chain}[out]"
                )

        cmd = [
            self.ffmpeg_bin,
            "-y",
            "-v", "error",
            "-i", str(src),
            "-filter_complex", filter_complex,
            "-map", "[out]",
            "-t", f"{target_dur:.3f}",
            *codec_args,
            out_path,
        ]

        logger.info("Extending %s (%.2fs -> %.2fs) -> %s", src.name, src_dur, target_dur, out_path)
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError(f"FFmpeg beat extension failed: {stderr.decode(errors='replace').strip()}")

        return out_path
