"""
MONTA — Transition Planner (Layer 9)
======================================
Plans transitions between clips based on style config, act boundaries,
energy jumps, hero moments, and clip duration constraints.
"""

from __future__ import annotations

from typing import Any


class TransitionPlanner:
    """Plans transitions between clips based on style and mood."""

    TRANSITION_TYPES = [
        "cut",
        "fade",
        "dissolve",
        "zoom_in",
        "zoom_out",
        "slide",
        "glitch",
        "flash",
        "smash_cut",
    ]

    _MIN_CLIP_DURATION_FOR_TRANSITION_S = 0.8

    @staticmethod
    def _clip_duration(entry: dict[str, Any]) -> float:
        if "start" in entry and "end" in entry:
            return max(0.0, float(entry["end"]) - float(entry["start"]))
        if "timeline_start_ms" in entry and "timeline_end_ms" in entry:
            return max(0.0, (float(entry["timeline_end_ms"]) - float(entry["timeline_start_ms"])) / 1000.0)
        return float(entry.get("duration", 2.0))

    async def plan_transitions(self, timeline: list, style: dict) -> list:
        """Assign transition types to each cut point in ``timeline``."""
        if not timeline:
            return timeline

        style = style or {}
        base_raw = str(style.get("transitions", style.get("transition", "cut"))).lower().strip()
        base_transition = base_raw if base_raw in self.TRANSITION_TYPES else "cut"
        cut_speed = str(style.get("cut_speed", "medium")).lower().strip()
        strict_cuts = bool(style.get("strict_cuts", False))
        is_fast = cut_speed in ("fast", "aggressive")
        is_slow = cut_speed in ("slow", "calm")

        for i, entry in enumerate(timeline):
            if i == 0:
                entry["transition"] = "cut"
                continue

            prev = timeline[i - 1]
            # Short clips cannot safely absorb a long transition overlap
            if (
                self._clip_duration(prev) < self._MIN_CLIP_DURATION_FOR_TRANSITION_S
                or self._clip_duration(entry) < self._MIN_CLIP_DURATION_FOR_TRANSITION_S
            ):
                entry["transition"] = "cut"
                continue

            if strict_cuts:
                entry["transition"] = "cut"
                continue

            prev_act = prev.get("act", prev.get("act_id"))
            curr_act = entry.get("act", entry.get("act_id"))
            act_changed = prev_act is not None and curr_act is not None and prev_act != curr_act

            prev_mood = prev.get("mood")
            curr_mood = entry.get("mood")
            mood_changed = bool(prev_mood and curr_mood and prev_mood != curr_mood)

            prev_energy = float(prev.get("energy", 5.0))
            curr_energy = float(entry.get("energy", 5.0))
            energy_delta = curr_energy - prev_energy

            is_hero = bool(entry.get("is_hero", False))

            if is_hero:
                chosen = "flash" if is_fast else ("dissolve" if is_slow else "zoom_in")
            elif act_changed:
                chosen = "glitch" if cut_speed == "aggressive" else ("flash" if is_fast else "dissolve")
            elif energy_delta >= 3.0:
                chosen = "smash_cut" if is_fast else "zoom_in"
            elif energy_delta <= -3.0:
                chosen = "fade"
            elif mood_changed:
                chosen = "dissolve" if not is_fast else "slide"
            else:
                chosen = base_transition

            entry["transition"] = chosen if chosen in self.TRANSITION_TYPES else "cut"

        return timeline
