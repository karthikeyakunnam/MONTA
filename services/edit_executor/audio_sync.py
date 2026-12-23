"""
MONTA — Audio Sync
====================
Synchronize audio tracks with video edits by detecting beat grids and aligning
cut boundaries to nearby beats before muxing.
"""

from __future__ import annotations

import asyncio
import math
import struct
import tempfile
import uuid
from pathlib import Path
from typing import Any, Optional

from services.edit_executor.ffmpeg_runner import FFmpegRunner


class AudioSync:
    """Synchronize audio with video edits."""

    def __init__(self, runner: Optional[FFmpegRunner] = None, default_bpm: float = 120.0):
        self.runner = runner or FFmpegRunner()
        self.default_bpm = max(40.0, float(default_bpm))

    async def detect_beats(
        self,
        audio_path: str,
        duration_s: Optional[float] = None,
        bpm: Optional[float] = None,
    ) -> list[float]:
        """Detect beat timestamps in seconds.

        Uses PCM energy onset analysis via FFmpeg when the audio file exists and
        no explicit BPM is forced; falls back cleanly to a regular beat grid.
        """
        effective_bpm = float(bpm) if bpm and bpm > 0 else self.default_bpm
        beat_interval = 60.0 / effective_bpm

        path = Path(audio_path)
        if duration_s is None and path.is_file():
            try:
                duration_s = await self.runner.probe_duration(str(path))
            except Exception:
                duration_s = None

        if path.is_file() and bpm is None:
            onsets = await self._detect_energy_onsets(str(path), min_gap_s=beat_interval * 0.5)
            if len(onsets) >= 2:
                return onsets

        total = max(beat_interval, float(duration_s or 30.0))
        beats: list[float] = []
        t = 0.0
        while t <= total + 1e-6:
            beats.append(round(t, 3))
            t += beat_interval
        return beats

    async def _detect_energy_onsets(self, audio_path: str, min_gap_s: float = 0.25) -> list[float]:
        """Decode mono 8 kHz s16le PCM via ffmpeg and locate short-term energy peaks."""
        sample_rate = 8000
        hop_samples = 400  # 50ms windows
        argv = [
            self.runner.ffmpeg_bin,
            "-v", "error",
            "-i", audio_path,
            "-ac", "1",
            "-ar", str(sample_rate),
            "-f", "s16le",
            "pipe:1",
        ]
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            pcm_bytes, _ = await asyncio.wait_for(proc.communicate(), timeout=30.0)
            if proc.returncode != 0 or len(pcm_bytes) < hop_samples * 4:
                return []
        except Exception:
            return []

        sample_count = len(pcm_bytes) // 2
        samples = struct.unpack(f"<{sample_count}h", pcm_bytes[: sample_count * 2])

        energies: list[float] = []
        for idx in range(0, sample_count - hop_samples + 1, hop_samples):
            frame = samples[idx : idx + hop_samples]
            rms = math.sqrt(sum(s * s for s in frame) / hop_samples)
            energies.append(rms)

        if len(energies) < 3:
            return []

        mean_e = sum(energies) / len(energies)
        threshold = mean_e * 1.25
        hop_s = hop_samples / sample_rate
        beats: list[float] = []
        last_beat = -min_gap_s

        for i in range(1, len(energies) - 1):
            if energies[i] >= threshold and energies[i] >= energies[i - 1] and energies[i] >= energies[i + 1]:
                t = i * hop_s
                if t - last_beat >= min_gap_s:
                    beats.append(round(t, 3))
                    last_beat = t
        return beats

    @staticmethod
    def align_cuts_to_beats(
        timeline: list[dict[str, Any]],
        beats: list[float],
        max_shift_s: float = 0.25,
        min_clip_duration_s: float = 0.3,
    ) -> list[dict[str, Any]]:
        """Snap interior cut points to the nearest beat within ``max_shift_s``.

        Returns a new list of timeline entry dicts preserving contiguous non-overlapping
        boundaries and minimum clip duration.
        """
        if not timeline:
            return []

        aligned = [dict(entry) for entry in timeline]
        if not beats or len(aligned) < 2:
            return aligned

        sorted_beats = sorted(beats)

        for i in range(len(aligned) - 1):
            curr = aligned[i]
            nxt = aligned[i + 1]
            cut_time = float(curr.get("end", nxt.get("start", 0.0)))
            curr_start = float(curr.get("start", 0.0))
            nxt_end = float(nxt.get("end", cut_time + min_clip_duration_s))

            nearest = min(sorted_beats, key=lambda b: abs(b - cut_time))
            if abs(nearest - cut_time) <= max_shift_s:
                if (nearest - curr_start) >= min_clip_duration_s and (nxt_end - nearest) >= min_clip_duration_s:
                    snapped = round(nearest, 3)
                    curr["end"] = snapped
                    nxt["start"] = snapped
                    curr["beat_aligned"] = True
                    nxt["beat_aligned"] = True

        return aligned

    async def sync(
        self,
        video_path: str,
        audio_path: str,
        timeline: list,
        output_path: Optional[str] = None,
        bpm: Optional[float] = None,
        max_shift_s: float = 0.25,
    ) -> str:
        """Sync audio track to video timeline, aligning beats to cuts and muxing audio."""
        total_duration = max((float(e.get("end", 0.0)) for e in timeline), default=0.0) or None
        beats = await self.detect_beats(audio_path, duration_s=total_duration, bpm=bpm)
        aligned = self.align_cuts_to_beats(timeline, beats, max_shift_s=max_shift_s)
        # Update caller's timeline list in-place with aligned cut points
        timeline[:] = aligned

        if output_path is None:
            out_dir = Path(tempfile.gettempdir()) / "monta_audio_sync"
            out_dir.mkdir(parents=True, exist_ok=True)
            output_path = str(out_dir / f"synced_{uuid.uuid4().hex[:8]}.mp4")

        return await self.runner.add_audio(video_path, audio_path, output_path)
