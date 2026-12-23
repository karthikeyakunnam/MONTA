"""MONTA — Scene Detection Wrapper (delegates to Layer 6 intelligence signals)."""

from __future__ import annotations

from orchestration.agents.intelligence.media import FFmpegMediaBackend
from orchestration.agents.intelligence.signals import compute_signals


class SceneDetector:
    """Thin wrapper delegating scene cut detection to ``orchestration.agents.intelligence``."""

    def __init__(self, media_backend: FFmpegMediaBackend | None = None, sample_fps: float = 2.0):
        self._media = media_backend or FFmpegMediaBackend()
        self.sample_fps = sample_fps

    async def detect_cuts(self, video_path: str, threshold: float = 30.0) -> list[float]:
        """Detect scene cut timestamps (in seconds) using Layer 6 signal analysis."""
        _ = threshold  # Layer 6 compute_signals uses adaptive MAD outlier detection
        frames = await self._media.sample_luma_frames(video_path, fps=self.sample_fps)
        signals = compute_signals(frames, sample_fps=self.sample_fps)
        return [round(float(ts), 3) for ts in signals.cut_timestamps_s]
