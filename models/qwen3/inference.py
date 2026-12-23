"""MONTA — Qwen 3 Inference Wrapper (delegates to shared.local_runtime)."""

from __future__ import annotations

from shared.local_runtime import OllamaRuntime
from shared.providers.base import GenerationConfig, Message


class Qwen3Inference:
    """Thin text-generation wrapper delegating to ``shared.local_runtime.OllamaRuntime``."""

    def __init__(self, model: str = "qwen2.5:7b", runtime: OllamaRuntime | None = None):
        self.model = model
        self._runtime = runtime or OllamaRuntime()

    async def generate(self, prompt: str, max_tokens: int = 2048, temperature: float = 0.7) -> str:
        """Generate text via the configured local runtime."""
        response = await self._runtime.generate_chat(
            messages=[Message.user(prompt)],
            model=self.model,
            config=GenerationConfig(temperature=temperature, max_output_tokens=max_tokens),
        )
        return response.text
