"""MONTA — Gemini Vision Analysis Wrapper (delegates to Layer 6 intelligence)."""

from __future__ import annotations

from orchestration.agents.intelligence.media import FFmpegMediaBackend
from orchestration.agents.intelligence.signals import compute_signals
from vision.gemini_vision.client import GeminiVisionClient


class GeminiAnalysis:
    """High-level analysis wrapper delegating to Layer 6 signals and ``GeminiVisionClient``."""

    def __init__(self, client: GeminiVisionClient | None = None, media_backend: FFmpegMediaBackend | None = None):
        self._client = client
        self._media = media_backend or FFmpegMediaBackend()

    async def detect_scenes(self, video_path: str) -> list[float]:
        """Detect scene boundary timestamps in a video via Layer 6 signal analysis."""
        frames = await self._media.sample_luma_frames(video_path, fps=2.0)
        signals = compute_signals(frames, sample_fps=2.0)
        return [round(float(ts), 3) for ts in signals.cut_timestamps_s]

    async def detect_emotions(self, video_path: str) -> list[str]:
        """Analyze dominant emotional cues via ``GeminiVisionClient`` when configured."""
        client = self._client or GeminiVisionClient()
        text = await client.analyze_video(
            video_path,
            "List the dominant emotions visible in these keyframes as a comma-separated list.",
        )
        return [item.strip() for item in text.split(",") if item.strip()]
