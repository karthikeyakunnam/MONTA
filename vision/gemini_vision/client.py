"""MONTA — Gemini Vision Client Wrapper (delegates to shared.providers & Layer 6)."""

from __future__ import annotations

import os
from pathlib import Path

from orchestration.agents.intelligence.media import FFmpegMediaBackend
from shared.providers.base import GenerationConfig, ImagePart, Message
from shared.providers.gemini import GeminiProvider


class GeminiVisionClient:
    """Thin wrapper delegating Gemini visual analysis to ``shared.providers.gemini``."""

    def __init__(self, api_key: str | None = None, model: str = "gemini-2.0-flash"):
        self.api_key = api_key or os.getenv("GEMINI_API_KEY", "")
        self.model = model
        self._provider = GeminiProvider(api_key=self.api_key)
        self._media = FFmpegMediaBackend()

    async def analyze_image(self, image_path: str, prompt: str) -> str:
        """Analyze an image file with Gemini via ``GeminiProvider``."""
        image_bytes = Path(image_path).read_bytes()
        part = ImagePart(data=image_bytes, mime_type="image/jpeg")
        response = await self._provider.generate(
            messages=[Message.user(prompt, images=(part,))],
            model=self.model,
            config=GenerationConfig(temperature=0.2, max_output_tokens=1024),
        )
        return response.text

    async def analyze_video(self, video_path: str, prompt: str) -> str:
        """Extract representative keyframes and analyze them with ``GeminiProvider``."""
        keyframes = await self._media.extract_keyframes(video_path, count=4)
        parts = tuple(ImagePart(data=frame, mime_type="image/jpeg") for frame in keyframes)
        response = await self._provider.generate(
            messages=[Message.user(prompt, images=parts)],
            model=self.model,
            config=GenerationConfig(temperature=0.2, max_output_tokens=1024),
        )
        return response.text
