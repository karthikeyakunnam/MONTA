"""MONTA — Qwen-VL Inference Pipeline Wrapper."""

from __future__ import annotations

from typing import Any

from vision.qwen_vl.model import QwenVLModel


class QwenVLInference:
    """Batch inference wrapper delegating to ``QwenVLModel`` / ``shared.local_runtime``."""

    def __init__(self, model: QwenVLModel | None = None):
        self._model = model or QwenVLModel()

    async def run(self, frames: list[Any], prompts: list[str]) -> list[str]:
        """Run frame-level vision analysis across paired frames and prompts."""
        outputs: list[str] = []
        for frame, prompt in zip(frames, prompts):
            outputs.append(await self._model.analyze_frame(frame, prompt))
        return outputs
