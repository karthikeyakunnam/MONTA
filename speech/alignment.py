"""
MONTA — Word-Level Alignment for captions
===========================================
Produces monotonic, word-level timestamps from Whisper transcription segments,
preserving native Whisper word timestamps when present and interpolating
character-weighted timings when only segment-level timestamps are available.
"""

from __future__ import annotations

import re
from typing import Any


_PUNCT_PAUSE_WEIGHT = {
    ",": 1.2,
    ";": 1.4,
    ":": 1.3,
    ".": 1.8,
    "!": 1.8,
    "?": 1.8,
}


def _word_weight(token: str) -> float:
    """Estimate relative spoken duration weight for a word token."""
    stripped = token.strip()
    if not stripped:
        return 0.0
    alpha_len = len(re.sub(r"[^A-Za-z0-9]", "", stripped))
    base = max(1.0, float(alpha_len))
    trailing = stripped[-1]
    return base + _PUNCT_PAUSE_WEIGHT.get(trailing, 0.0)


class WordAligner:
    """Align words to timestamps for caption generation."""

    async def align(self, segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Create word-level timestamps from Whisper segments.

        Each returned item has:
            {"word": str, "start": float, "end": float, "probability": float}
        """
        aligned: list[dict[str, Any]] = []
        cursor = 0.0

        for seg in segments or []:
            seg_start = max(cursor, float(seg.get("start", cursor)))
            seg_end = max(seg_start, float(seg.get("end", seg_start)))
            native_words = seg.get("words")

            if isinstance(native_words, list) and native_words:
                for w in native_words:
                    text = str(w.get("word", w.get("text", ""))).strip()
                    if not text:
                        continue
                    w_start = max(cursor, float(w.get("start", seg_start)))
                    w_end = max(w_start, float(w.get("end", w_start)))
                    if seg_end > seg_start:
                        w_start = min(w_start, seg_end)
                        w_end = min(max(w_end, w_start), seg_end)
                    aligned.append({
                        "word": text,
                        "start": round(w_start, 3),
                        "end": round(w_end, 3),
                        "probability": round(float(w.get("probability", 1.0)), 4),
                    })
                    cursor = max(cursor, w_end)
                continue

            raw_text = str(seg.get("text", "")).strip()
            tokens = [t for t in raw_text.split() if t]
            if not tokens:
                cursor = max(cursor, seg_end)
                continue

            seg_dur = max(0.0, seg_end - seg_start)
            weights = [_word_weight(t) for t in tokens]
            total_weight = sum(weights) or float(len(tokens))

            t_pos = seg_start
            for idx, (tok, weight) in enumerate(zip(tokens, weights)):
                w_start = t_pos
                if idx == len(tokens) - 1:
                    w_end = seg_end
                else:
                    w_end = min(seg_end, w_start + seg_dur * (weight / total_weight))
                aligned.append({
                    "word": tok,
                    "start": round(w_start, 3),
                    "end": round(max(w_start, w_end), 3),
                    "probability": round(float(seg.get("probability", 1.0)), 4),
                })
                t_pos = max(w_start, w_end)
            cursor = max(cursor, seg_end)

        return aligned

    @staticmethod
    def group_words(
        words: list[dict[str, Any]],
        max_words: int = 4,
        max_duration: float = 2.5,
    ) -> list[dict[str, Any]]:
        """Group aligned words into readable caption chunks."""
        if not words:
            return []

        max_words = max(1, int(max_words))
        max_duration = max(0.2, float(max_duration))
        chunks: list[dict[str, Any]] = []
        current: list[dict[str, Any]] = []

        for w in words:
            if not current:
                current.append(w)
                continue
            projected_dur = float(w["end"]) - float(current[0]["start"])
            if len(current) >= max_words or projected_dur > max_duration:
                chunks.append({
                    "start": current[0]["start"],
                    "end": current[-1]["end"],
                    "text": " ".join(item["word"] for item in current),
                    "words": list(current),
                })
                current = [w]
            else:
                current.append(w)

        if current:
            chunks.append({
                "start": current[0]["start"],
                "end": current[-1]["end"],
                "text": " ".join(item["word"] for item in current),
                "words": list(current),
            })
        return chunks
