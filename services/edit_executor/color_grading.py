"""
MONTA — Color Grading
=======================
Apply color grading using LUTs when available or deterministic FFmpeg eq/colorbalance filters.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from services.edit_executor.ffmpeg_runner import FFmpegRunner
from services.style_engine.mapper import StyleMapper


class ColorGrading:
    """Apply color grades and exposure adjustments to video."""

    LUT_MAP = {
        "orange_teal": "orange_teal.cube",
        "dark": "dark_dramatic.cube",
        "vibrant": "warm_vibrant.cube",
        "bw": "black_white.cube",
        "vintage": "vintage_film.cube",
        "neon": "neon_glow.cube",
    }

    def __init__(
        self,
        runner: Optional[FFmpegRunner] = None,
        luts_dir: Optional[str | Path] = None,
    ):
        self.runner = runner or FFmpegRunner()
        self.luts_dir = Path(luts_dir) if luts_dir is not None else Path(__file__).parent / "luts"

    def resolve_lut_path(self, grade: str) -> Optional[Path]:
        """Return the resolved .cube LUT path if it exists on disk."""
        lut_name = self.LUT_MAP.get(grade.lower().strip())
        if not lut_name:
            return None
        candidate = self.luts_dir / lut_name
        return candidate if candidate.is_file() else None

    def build_grade_filter(self, grade: str) -> str:
        """Build an FFmpeg video filter expression for a named color grade."""
        adj = StyleMapper.resolve_color_adjustment(grade)
        if adj is None:
            return "eq=brightness=0.000:contrast=1.000:saturation=1.000:gamma=1.000"

        parts = [
            f"eq=brightness={adj.brightness:.3f}:contrast={adj.contrast:.3f}"
            f":saturation={adj.saturation:.3f}:gamma={adj.gamma:.3f}"
        ]
        balance_parts = []
        if adj.shadow_coolness:
            balance_parts.extend((f"rs={-0.08 * adj.shadow_coolness:.3f}", f"bs={0.08 * adj.shadow_coolness:.3f}"))
        if adj.highlight_warmth:
            balance_parts.extend((f"rh={0.08 * adj.highlight_warmth:.3f}", f"bh={-0.08 * adj.highlight_warmth:.3f}"))
        if balance_parts:
            parts.append(f"colorbalance={':'.join(balance_parts)}:pl=1")
        if adj.vignette > 0:
            angle = 1.570796 - (1.35 * adj.vignette)
            parts.append(f"vignette=angle={angle:.4f}")
        return ",".join(parts)

    async def apply_grade(self, video_path: str, grade: str, output_path: str) -> str:
        """Apply color grade to video using a .cube LUT if present, else FFmpeg eq/colorbalance."""
        lut_path = self.resolve_lut_path(grade)
        if lut_path is not None:
            return await self.runner.apply_lut(video_path, str(lut_path), output_path)
        vf = self.build_grade_filter(grade)
        return await self.runner.run_video_filter(video_path, vf, output_path)

    async def adjust_exposure(
        self,
        video_path: str,
        exposure: float,
        output_path: Optional[str] = None,
    ) -> str:
        """Adjust video exposure in [-1.0, 1.0] using FFmpeg eq/curves filter."""
        clamped = max(-1.0, min(1.0, float(exposure)))
        if output_path is None:
            src = Path(video_path)
            output_path = str(src.with_name(f"{src.stem}_exp{src.suffix or '.mp4'}"))
        # Map exposure delta to brightness + gentle gamma curve
        gamma = round(max(0.2, min(3.0, 1.0 + clamped * 0.5)), 3)
        vf = f"eq=brightness={clamped * 0.25:.3f}:gamma={gamma:.3f}"
        return await self.runner.run_video_filter(video_path, vf, output_path)
