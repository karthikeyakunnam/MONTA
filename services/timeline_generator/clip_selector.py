"""
MONTA — Clip Selector (Layer 9)
=================================
Scores and selects the best clips for each story act based on theme,
emotion, scene/action tags, energy affinity, and visual quality.
"""

from __future__ import annotations

import re
from typing import Any, Optional, Set


_HIGH_ENERGY_THEMES = frozenset({
    "climax", "peak", "hero", "hype", "intense", "intensity", "action",
    "aggressive", "drop", "explosive", "motivation", "motivational", "sprint",
})
_LOW_ENERGY_THEMES = frozenset({
    "intro", "opener", "opening", "calm", "slow", "reflection", "outro",
    "resolution", "struggle", "ambient", "quiet", "peaceful", "setup",
})
_MID_ENERGY_THEMES = frozenset({
    "build", "buildup", "progress", "preparation", "development", "journey", "transition",
})


def _tokenize(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def _extract_tags(clip: dict[str, Any]) -> set[str]:
    tokens: set[str] = set()
    for field in ("emotion", "mood", "scene_type", "scene", "story_role", "role", "shot_type"):
        val = clip.get(field)
        if isinstance(val, str):
            tokens |= _tokenize(val)
    for list_field in ("activities", "actions", "visual_tags", "tags", "objects"):
        items = clip.get(list_field) or []
        for item in items:
            if isinstance(item, str):
                tokens |= _tokenize(item)
    for cand in clip.get("story_role_candidates") or []:
        if isinstance(cand, dict) and cand.get("role"):
            tokens |= _tokenize(str(cand["role"]))
    return tokens


def _target_energy(theme_tokens: set[str], explicit_energy: Optional[float] = None) -> Optional[float]:
    if explicit_energy is not None:
        return float(explicit_energy)
    if theme_tokens & _HIGH_ENERGY_THEMES:
        return 8.5
    if theme_tokens & _LOW_ENERGY_THEMES:
        return 3.0
    if theme_tokens & _MID_ENERGY_THEMES:
        return 5.5
    return None


class ClipSelector:
    """Selects and ranks the best clips for each story act."""

    def score_clip(
        self,
        act_theme: str | dict[str, Any],
        clip: dict[str, Any],
    ) -> float:
        """Compute a deterministic relevance score for a clip against an act theme."""
        if isinstance(act_theme, dict):
            theme_str = " ".join(
                str(act_theme.get(k, ""))
                for k in ("theme", "name", "mood", "purpose", "act_id")
                if act_theme.get(k)
            )
            explicit_energy = act_theme.get("target_energy")
        else:
            theme_str = str(act_theme or "")
            explicit_energy = None

        theme_tokens = _tokenize(theme_str)
        clip_tags = _extract_tags(clip)

        # 1. Tag / semantic token overlap
        overlap = len(theme_tokens & clip_tags)
        tag_score = overlap * 2.5

        # 2. Energy affinity (0..4 points)
        energy_score = 0.0
        target_e = _target_energy(theme_tokens, explicit_energy)
        clip_energy = clip.get("energy", clip.get("energy_estimate"))
        if target_e is not None and clip_energy is not None:
            diff = abs(float(clip_energy) - target_e)
            energy_score = max(0.0, 4.0 - diff * 0.5)

        # 3. Hero bonus when theme asks for climax/hero/peak
        hero_bonus = 0.0
        if clip.get("is_hero") and (theme_tokens & {"hero", "climax", "peak"}):
            hero_bonus = 2.0

        # 4. Quality bonus and issue penalty
        quality = float(clip.get("quality_score", clip.get("visual_score", 0.5)))
        quality_bonus = max(0.0, min(1.0, quality)) * 1.5
        issues = clip.get("quality_issues") or []
        issue_penalty = len(issues) * 0.75

        return round(tag_score + energy_score + hero_bonus + quality_bonus - issue_penalty, 4)

    async def select(
        self,
        act_theme: str | dict[str, Any],
        clips: list,
        max_clips: Optional[int] = None,
        exclude_ids: Optional[Set[str]] = None,
    ) -> list:
        """Select and rank clips matching an act's theme based on analysis metadata."""
        if not clips:
            return []

        excluded = set(exclude_ids or ())
        scored: list[tuple[float, str, Any]] = []
        for idx, clip in enumerate(clips):
            clip_dict = clip if isinstance(clip, dict) else (
                clip.model_dump(mode="python") if hasattr(clip, "model_dump") else dict(vars(clip))
            )
            cid = str(clip_dict.get("clip_id", f"clip_{idx}"))
            if cid in excluded:
                continue
            score = self.score_clip(act_theme, clip_dict)
            scored.append((score, cid, clip))

        # Sort descending by score, deterministic ascending tie-break by clip_id
        scored.sort(key=lambda item: (-item[0], item[1]))

        selected = [item[2] for item in scored]
        if max_clips is not None:
            selected = selected[: max(0, int(max_clips))]
        return selected
