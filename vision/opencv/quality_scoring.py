"""MONTA — Quality Scoring Wrapper (delegates to Layer 6 intelligence signals)."""

from __future__ import annotations

from orchestration.agents.intelligence.media import FFmpegMediaBackend
from orchestration.agents.intelligence.signals import compute_signals


class QualityScorer:
    """Thin wrapper delegating visual quality scoring to ``orchestration.agents.intelligence``."""

    def __init__(self, media_backend: FFmpegMediaBackend | None = None, sample_fps: float = 2.0):
        self._media = media_backend or FFmpegMediaBackend()
        self.sample_fps = sample_fps

    async def score(self, video_path: str) -> dict:
        """Score lighting, stability, focus (sharpness), and contrast using Layer 6 signals."""
        frames = await self._media.sample_luma_frames(video_path, fps=self.sample_fps)
        signals = compute_signals(frames, sample_fps=self.sample_fps)
        lighting = max(0.0, min(1.0, 1.0 - abs(signals.brightness - 0.5) * 1.6 - signals.clipped_fraction))
        stability = max(0.0, min(1.0, 1.0 - min(1.0, signals.camera_jitter * 2.0)))
        focus = max(0.0, min(1.0, signals.sharpness / 0.02))
        composition = max(0.0, min(1.0, signals.contrast * 3.0))
        return {
            "lighting": round(lighting, 4),
            "stability": round(stability, 4),
            "focus": round(focus, 4),
            "composition": round(composition, 4),
            "brightness": round(float(signals.brightness), 4),
            "contrast": round(float(signals.contrast), 4),
            "sharpness": round(float(signals.sharpness), 6),
        }
