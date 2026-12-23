"""MONTA — Llama 3 Loader Wrapper (delegates to shared.local_runtime)."""

from __future__ import annotations

from shared.local_runtime import OllamaRuntime
from shared.local_runtime.base import RuntimeHealth


class Llama3Loader:
    """Thin loader delegating Llama model availability checks to ``shared.local_runtime``."""

    def __init__(self, runtime: OllamaRuntime | None = None, default_model: str = "llama3.1:8b"):
        self._runtime = runtime or OllamaRuntime()
        self.default_model = default_model

    async def load(self, model_path: str | None = None) -> dict:
        """Verify runtime health and return resolved Llama model handle metadata."""
        target = model_path or self.default_model
        health: RuntimeHealth = await self._runtime.health_check()
        installed = any(m.name == target or m.name.startswith(f"{target}:") for m in health.loaded_models)
        return {
            "model": target,
            "runtime": health.runtime_type.value,
            "available": health.available,
            "installed": installed,
        }
