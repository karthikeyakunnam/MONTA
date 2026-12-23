"""
MONTA — Transition Effects
============================
Apply visual transitions between video clips via FFmpegRunner.
"""

from __future__ import annotations

import tempfile
import uuid
from pathlib import Path
from typing import Optional

from services.edit_executor.ffmpeg_runner import FFmpegRunner


class TransitionEngine:
    """Apply visual transitions between two video clips."""

    TRANSITION_MAP: dict[str, Optional[str]] = {
        "cut": None,
        "smash_cut": None,
        "fade": "fade",
        "dissolve": "dissolve",
        "crossfade": "fade",
        "fade_black": "fadeblack",
        "fade_white": "fadewhite",
        "flash": "fadewhite",
        "wipe_left": "wipeleft",
        "wipe_right": "wiperight",
        "slide": "slideleft",
        "slide_left": "slideleft",
        "slide_right": "slideright",
        "zoom_in": "zoomin",
        "zoom_out": "smoothup",
        "glitch": "pixelize",
    }

    def __init__(self, runner: Optional[FFmpegRunner] = None, output_dir: Optional[str | Path] = None):
        self.runner = runner or FFmpegRunner()
        self.output_dir = Path(output_dir) if output_dir is not None else Path(tempfile.gettempdir()) / "monta_transitions"

    @classmethod
    def supported_transitions(cls) -> list[str]:
        return sorted(cls.TRANSITION_MAP.keys())

    @classmethod
    def resolve_xfade(cls, transition_type: str) -> Optional[str]:
        key = str(transition_type or "cut").lower().strip()
        if key not in cls.TRANSITION_MAP:
            return "fade"
        return cls.TRANSITION_MAP[key]

    async def apply(
        self,
        clip_a: str,
        clip_b: str,
        transition_type: str,
        output_path: Optional[str] = None,
        duration: float = 0.5,
        offset: Optional[float] = None,
    ) -> str:
        """Apply a visual transition between two clips and return the output path."""
        if output_path is None:
            self.output_dir.mkdir(parents=True, exist_ok=True)
            output_path = str(self.output_dir / f"transition_{uuid.uuid4().hex[:8]}.mp4")

        xfade_name = self.resolve_xfade(transition_type)
        if xfade_name is None:
            return await self.runner.concat_clips([clip_a, clip_b], output_path)

        return await self.runner.apply_transition(
            clip_a=clip_a,
            clip_b=clip_b,
            transition=xfade_name,
            output=output_path,
            duration=duration,
            offset=offset,
        )
