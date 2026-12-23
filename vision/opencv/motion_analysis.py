"""MONTA — Motion Analysis Wrapper (delegates to Layer 6 intelligence signals)."""

from __future__ import annotations

from orchestration.agents.intelligence.media import FFmpegMediaBackend
from orchestration.agents.intelligence.signals import compute_signals


class MotionAnalyzer:
    """Thin wrapper delegating motion analysis to ``orchestration.agents.intelligence``."""

    def __init__(self, media_backend: FFmpegMediaBackend | None = None, sample_fps: float = 2.0):
        self._media = media_backend or FFmpegMediaBackend()
        self.sample_fps = sample_fps

    async def analyze(self, video_path: str) -> dict:
        """Analyze motion intensity and dominant camera direction via Layer 6 signal metrics."""
        frames = await self._media.sample_luma_frames(video_path, fps=self.sample_fps)
        signals = compute_signals(frames, sample_fps=self.sample_fps)
        return {
            "motion_intensity": round(float(signals.motion_mean), 4),
            "motion_std": round(float(signals.motion_std), 4),
            "dominant_direction": signals.camera_axis,
            "camera_speed": round(float(signals.camera_speed), 4),
            "camera_jitter": round(float(signals.camera_jitter), 4),
            "peak_motion_time_s": round(float(signals.peak_motion_time_s), 3),
        }
