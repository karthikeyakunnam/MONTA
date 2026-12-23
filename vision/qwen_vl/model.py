"""MONTA — Qwen-VL Model Wrapper (delegates to shared.local_runtime & Layer 6)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from orchestration.agents.intelligence.local_vision import VLM_DESCRIBE_PROMPT
from orchestration.agents.intelligence.media import FFmpegMediaBackend
from shared.local_runtime import OllamaRuntime
from shared.providers.base import GenerationConfig, ImagePart, Message


class QwenVLModel:
    """Thin wrapper routing multimodal frame/video analysis through ``shared.local_runtime``."""

    def __init__(self, model_path: str | None = None, runtime: OllamaRuntime | None = None):
        self.model_name = model_path or "qwen2.5vl:7b"
        self._runtime = runtime or OllamaRuntime()
        self._media = FFmpegMediaBackend()

    async def analyze_frame(self, frame: bytes | str | Path, prompt: str = VLM_DESCRIBE_PROMPT) -> str:
        """Analyze a single JPEG/PNG frame (raw bytes or file path) with a text prompt."""
        image_bytes = frame if isinstance(frame, (bytes, bytearray)) else Path(frame).read_bytes()
        part = ImagePart(data=bytes(image_bytes), mime_type="image/jpeg")
        response = await self._runtime.generate_chat(
            messages=[Message.user(prompt, images=(part,))],
            model=self.model_name,
            config=GenerationConfig(temperature=0.2, max_output_tokens=512),
        )
        return response.text

    async def analyze_video(
        self,
        video_path: str,
        prompt: str = VLM_DESCRIBE_PROMPT,
        sample_rate: int = 1,
    ) -> list[dict[str, Any]]:
        """Sample keyframes via ``FFmpegMediaBackend`` and describe each frame."""
        max_frames = max(1, min(4, int(sample_rate) if sample_rate else 2))
        keyframes = await self._media.extract_keyframes(video_path, count=max_frames)
        results: list[dict[str, Any]] = []
        for idx, frame_bytes in enumerate(keyframes):
            description = await self.analyze_frame(frame_bytes, prompt)
            results.append({"frame_index": idx, "description": description, "model": self.model_name})
        return results
