"""
MONTA — FFmpeg Runner
=======================
Async wrapper around FFmpeg/FFprobe for discrete video processing operations.
Always executes structured argv arrays (never shell strings).
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
from pathlib import Path
from typing import List, Optional


_XFADE_MAP: dict[str, str] = {
    "fade": "fade",
    "dissolve": "dissolve",
    "crossfade": "fade",
    "fade_black": "fadeblack",
    "fadeblack": "fadeblack",
    "fade_white": "fadewhite",
    "fadewhite": "fadewhite",
    "flash": "fadewhite",
    "wipe_left": "wipeleft",
    "wipeleft": "wipeleft",
    "wipe_right": "wiperight",
    "wiperight": "wiperight",
    "slide_left": "slideleft",
    "slideleft": "slideleft",
    "slide_right": "slideright",
    "slideright": "slideright",
    "zoom_in": "zoomin",
    "zoomin": "zoomin",
    "zoom_out": "smoothup",
    "glitch": "pixelize",
}


class FFmpegRunner:
    """Execute structured FFmpeg commands for video editing."""

    def __init__(
        self,
        threads: int = 4,
        ffmpeg_bin: str = "ffmpeg",
        ffprobe_bin: str = "ffprobe",
        timeout_s: float = 300.0,
    ):
        self.threads = max(1, int(threads))
        self.ffmpeg_bin = ffmpeg_bin
        self.ffprobe_bin = ffprobe_bin
        self.timeout_s = timeout_s

    async def _run(self, args: list[str]) -> str:
        """Run an FFmpeg command and return stderr output on success."""
        argv = [self.ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error", "-threads", str(self.threads), *args]
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=self.timeout_s)
        except asyncio.TimeoutError as exc:
            proc.kill()
            await proc.wait()
            raise TimeoutError(f"FFmpeg command timed out after {self.timeout_s}s") from exc

        err_text = stderr.decode("utf-8", errors="replace").strip()
        if proc.returncode != 0:
            raise RuntimeError(f"FFmpeg exited with code {proc.returncode}: {err_text}")
        return err_text

    async def probe_duration(self, media_path: str) -> float:
        """Return media duration in seconds using ffprobe."""
        argv = [
            self.ffprobe_bin,
            "-v", "error",
            "-show_entries", "format=duration",
            "-of", "json",
            str(media_path),
        ]
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=30.0)
        if proc.returncode != 0:
            err = stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"ffprobe failed for {media_path}: {err}")
        data = json.loads(stdout.decode("utf-8", errors="replace") or "{}")
        dur = float(data.get("format", {}).get("duration", 0.0))
        return max(0.0, dur)

    async def run_video_filter(
        self,
        input_path: str,
        vf: str,
        output_path: str,
        copy_audio: bool = True,
    ) -> str:
        """Apply a video filtergraph string to an input file."""
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        args = ["-i", str(input_path), "-vf", vf, "-c:v", "libx264", "-pix_fmt", "yuv420p"]
        if copy_audio:
            args.extend(["-c:a", "copy"])
        args.append(str(output_path))
        await self._run(args)
        return str(output_path)

    async def cut_clip(self, input_path: str, start: float, end: float, output_path: str) -> str:
        """Cut a clip to specified [start, end] time range in seconds."""
        if start < 0 or end <= start:
            raise ValueError(f"Invalid cut range: start={start}, end={end}")
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        await self._run([
            "-ss", f"{start:.4f}",
            "-to", f"{end:.4f}",
            "-i", str(input_path),
            "-c", "copy",
            str(output_path),
        ])
        return str(output_path)

    async def concat_clips(self, clip_paths: List[str], output_path: str) -> str:
        """Concatenate multiple clips into one using the FFmpeg concat demuxer."""
        if not clip_paths:
            raise ValueError("clip_paths must not be empty")
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        fd, list_path = tempfile.mkstemp(prefix="monta_concat_", suffix=".txt")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                for p in clip_paths:
                    escaped = str(Path(p).resolve()).replace("'", "'\\''")
                    fh.write(f"file '{escaped}'\n")
            await self._run([
                "-f", "concat",
                "-safe", "0",
                "-i", list_path,
                "-c", "copy",
                str(output_path),
            ])
        finally:
            try:
                os.unlink(list_path)
            except OSError:
                pass
        return str(output_path)

    async def apply_transition(
        self,
        clip_a: str,
        clip_b: str,
        transition: str,
        output: str,
        duration: float = 0.5,
        offset: Optional[float] = None,
    ) -> str:
        """Apply an FFmpeg xfade transition between two clips."""
        xfade_name = _XFADE_MAP.get(transition.lower().strip(), "fade")
        dur = max(0.05, float(duration))
        if offset is None:
            clip_a_dur = await self.probe_duration(clip_a)
            offset = max(0.0, clip_a_dur - dur)
        Path(output).parent.mkdir(parents=True, exist_ok=True)
        filter_complex = (
            f"[0:v]settb=AVTB[v0];"
            f"[1:v]settb=AVTB[v1];"
            f"[v0][v1]xfade=transition={xfade_name}:duration={dur:.3f}:offset={offset:.3f}[v]"
        )
        await self._run([
            "-i", str(clip_a),
            "-i", str(clip_b),
            "-filter_complex", filter_complex,
            "-map", "[v]",
            "-c:v", "libx264",
            "-pix_fmt", "yuv420p",
            str(output),
        ])
        return str(output)

    async def add_audio(self, video_path: str, audio_path: str, output_path: str) -> str:
        """Mux an audio track onto a video file."""
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        await self._run([
            "-i", str(video_path),
            "-i", str(audio_path),
            "-map", "0:v:0",
            "-map", "1:a:0",
            "-c:v", "copy",
            "-c:a", "aac",
            "-shortest",
            str(output_path),
        ])
        return str(output_path)

    async def apply_lut(self, input_path: str, lut_path: str, output_path: str) -> str:
        """Apply a 3D color LUT (.cube) to a video."""
        lut_file = Path(lut_path)
        if not lut_file.is_file():
            raise FileNotFoundError(f"LUT file not found: {lut_path}")
        escaped_lut = str(lut_file.resolve()).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")
        return await self.run_video_filter(input_path, f"lut3d=file='{escaped_lut}'", output_path)

    async def resize(self, input_path: str, width: int, height: int, output_path: str) -> str:
        """Resize video to specified dimensions while preserving aspect ratio via padding."""
        if width <= 0 or height <= 0:
            raise ValueError(f"Invalid dimensions: {width}x{height}")
        vf = f"scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1"
        return await self.run_video_filter(input_path, vf, output_path)
