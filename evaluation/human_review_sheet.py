"""
MONTA — 30-Edit Human Review Sheet & Correlation Evaluator
============================================================
Generates a structured 30-edit human review manifest (JSONL and CSV) spanning
diverse creative categories, pacing profiles, and English + all 9 Indian
languages (native script and code-mixed briefs).

Rubric fields per edit:
  - ``narrative_quality`` (0–10)
  - ``pacing`` (0–10)
  - ``shot_relevance`` (0–10)
  - ``audio_sync`` (0–10)
  - ``overall`` (0–10)
  - ``notes`` (free-text evidence note)

Once rated, computes:
  - Inter-rater Spearman rank correlation (overall + per rubric dimension)
  - Human-vs-Judge Spearman rank correlation + pairwise ranking accuracy
  - Production trust decision (n >= 30, rho >= 0.6, pairwise >= 0.7)
"""

from __future__ import annotations

import csv
import itertools
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Sequence

from evaluation.story_judge.agreement import MIN_N, MIN_PAIRWISE, MIN_RHO
from evaluation.video_intelligence.evaluate import spearman

RUBRIC_DIMENSIONS: tuple[str, ...] = (
    "narrative_quality",
    "pacing",
    "shot_relevance",
    "audio_sync",
)

MANIFEST_COLUMNS: tuple[str, ...] = (
    "edit_id",
    "category",
    "language",
    "pacing_profile",
    "target_duration_s",
    "prompt",
    "judge_overall_score",
    "rater_id",
    "narrative_quality",
    "pacing",
    "shot_relevance",
    "audio_sync",
    "overall",
    "notes",
)


@dataclass
class ReviewEntry:
    edit_id: str
    category: str
    language: str
    pacing_profile: str
    target_duration_s: float
    prompt: str
    judge_overall_score: float | None = None
    rater_id: str = ""
    narrative_quality: float | None = None
    pacing: float | None = None
    shot_relevance: float | None = None
    audio_sync: float | None = None
    overall: float | None = None
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "ReviewEntry":
        def _opt_float(v: Any) -> float | None:
            if v is None or v == "":
                return None
            return float(v)

        return cls(
            edit_id=str(raw["edit_id"]),
            category=str(raw["category"]),
            language=str(raw["language"]),
            pacing_profile=str(raw["pacing_profile"]),
            target_duration_s=float(raw["target_duration_s"]),
            prompt=str(raw["prompt"]),
            judge_overall_score=_opt_float(raw.get("judge_overall_score")),
            rater_id=str(raw.get("rater_id", "")),
            narrative_quality=_opt_float(raw.get("narrative_quality")),
            pacing=_opt_float(raw.get("pacing")),
            shot_relevance=_opt_float(raw.get("shot_relevance")),
            audio_sync=_opt_float(raw.get("audio_sync")),
            overall=_opt_float(raw.get("overall")),
            notes=str(raw.get("notes", "")),
        )


@dataclass(frozen=True)
class CorrelationSummary:
    n: int
    spearman_overall: float | None
    pairwise_accuracy: float | None
    spearman_by_dimension: dict[str, float | None]
    trusted: bool
    reasoning: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# 30 diverse edits covering English + all 9 Indian languages, multiple categories,
# and slow / medium / fast / aggressive / dynamic-arc pacing profiles.
THIRTY_EDIT_SPECS: tuple[tuple[str, str, str, str, float, str], ...] = (
    # --- English (12 edits) ---
    ("edit_01", "travel", "en", "slow_to_fast_arc", 30.0, "Cinematic mountain travel reel 30s, start calm at sunrise, build fast energy into the summit payoff."),
    ("edit_02", "fitness", "en", "aggressive", 20.0, "High-intensity gym deadlift montage 20s with aggressive cuts, Nike captions, and heavy trap drop."),
    ("edit_03", "wedding", "en", "slow", 45.0, "Slow romantic wedding highlight 45s with soft golden tones and emotional vows audio."),
    ("edit_04", "sports", "en", "fast", 25.0, "Fast street basketball highlight 25s synced to upbeat hip-hop beats."),
    ("edit_05", "documentary", "en", "medium", 60.0, "Minimalist documentary profile 60s with clean speech pacing and subtle ambient bed."),
    ("edit_06", "commercial", "en", "fast", 15.0, "Punchy 15s product launch reel for Instagram with crisp transitions and bold typography."),
    ("edit_07", "event", "en", "medium_to_fast_arc", 30.0, "Music festival aftermovie 30s, start atmospheric at dusk and explode into the mainstage drop."),
    ("edit_08", "cinematic", "en", "slow", 40.0, "Moody neon night city film 40s with slow lingering shots and nostalgic synthwave."),
    ("edit_09", "vlog", "en", "medium", 35.0, "Day-in-the-life Tokyo coffee vlog 35s with natural dialogue and warm color grade."),
    ("edit_10", "automotive", "en", "aggressive", 20.0, "Track-day supercar edit 20s with aggressive engine rev sync and speed ramps."),
    ("edit_11", "food", "en", "medium", 25.0, "Artisan street food montage 25s with rhythmic sizzling audio and macro closeups."),
    ("edit_12", "motivational", "en", "slow_to_aggressive_arc", 30.0, "David Goggins style running edit 30s, start quiet in the rain, end relentless and intense."),
    # --- Hindi & Hinglish (4 edits) ---
    ("edit_13", "wedding", "hi", "slow_to_fast_arc", 30.0, "शादी का वीडियो 30s, शुरुआत धीरे शांत, आखिर तेज़ जोश।"),
    ("edit_14", "travel", "hi-Latn", "fast", 25.0, "Ladakh yatra vlog 25s cinema style aur bahut tez cuts youtube shorts."),
    ("edit_15", "fitness", "hi", "aggressive", 20.0, "जिम व्यायाम रील 20s, बहुत तेज़ और धमाकेदार जोश।"),
    ("edit_16", "event", "hi-Latn", "medium", 35.0, "Janamdin party highlight 35s khushi aur yaadein emotional vibe."),
    # --- Telugu & Tenglish (3 edits) ---
    ("edit_17", "wedding", "te", "slow_to_fast_arc", 30.0, "పెళ్లి వీడియో 30s, మొదట మెల్లగా ప్రేమగా, చివర వేగంగా మాస్."),
    ("edit_18", "fitness", "te-Latn", "fast", 20.0, "Vyayamam gym video 20s chala mass veganga insta reel."),
    ("edit_19", "travel", "te", "slow", 35.0, "ప్రయాణం వీడియో 35s ప్రశాంతంగా మెల్లగా సినిమాటిక్."),
    # --- Tamil & Tanglish (3 edits) ---
    ("edit_20", "wedding", "ta", "slow_to_fast_arc", 25.0, "கல்யாணம் வீடியோ 25s, ஆரம்பம் மெதுவாக உணர்ச்சிபூர்வமான, கடைசி வேகமாக மாஸ்."),
    ("edit_21", "travel", "ta-Latn", "fast", 20.0, "Payanam roadtrip reel 20s romba vegama sema kollywood style."),
    ("edit_22", "sports", "ta", "fast", 25.0, "கிரிக்கெட் விளையாட்டு வீடியோ 25s வேகமாக வெறித்தனம்."),
    # --- Kannada (2 edits) ---
    ("edit_23", "travel", "kn", "slow_to_fast_arc", 30.0, "ಪ್ರವಾಸ ವಿಡಿಯೋ 30s, ಮೊದಲು ನಿಧಾನವಾಗಿ ಶಾಂತ, ಕೊನೆ ವೇಗವಾಗಿ ಮಾಸ್."),
    ("edit_24", "wedding", "kn-Latn", "slow", 40.0, "Maduve highlight video 40s nidhanavagi preethi nostalgic feel."),
    # --- Malayalam (2 edits) ---
    ("edit_25", "travel", "ml", "slow_to_fast_arc", 25.0, "യാത്ര വീഡിയോ 25s, തുടക്കം പതുക്കെ ശാന്തം, അവസാനം വേഗത്തിൽ മാസ്സ്."),
    ("edit_26", "event", "ml", "medium", 30.0, "പിറന്നാൾ ആഘോഷം വീഡിയോ 30s സന്തോഷം പൊളി റീൽ."),
    # --- Marathi (1 edit) ---
    ("edit_27", "wedding", "mr", "slow_to_fast_arc", 30.0, "लग्न व्हिडिओ 30s, सुरुवात हळू आणि भावनिक, शेवट वेगवान कडक."),
    # --- Bengali (1 edit) ---
    ("edit_28", "travel", "bn", "slow_to_fast_arc", 20.0, "ভ্রমণ ভিডিও 20s, শুরু ধীরে শান্ত, শেষ দ্রুত ফাটাফাটি।"),
    # --- Gujarati (1 edit) ---
    ("edit_29", "fitness", "gu", "slow_to_fast_arc", 15.0, "વ્યાયામ વિડિયો 15s, શરૂઆત ધીમે શાંત, અંત ઝડપી ધમાકેદાર."),
    # --- Punjabi (1 edit) ---
    ("edit_30", "wedding", "pa", "slow_to_fast_arc", 30.0, "ਵਿਆਹ ਦਾ ਵੀਡੀਓ 30s, ਸ਼ੁਰੂ ਹੌਲੀ ਪਿਆਰ, ਅੰਤ ਤੇਜ਼ ਬੱਲੇ।"),
)


def generate_review_manifest(
    judge_scores: dict[str, float] | None = None,
) -> list[ReviewEntry]:
    """Build the canonical 30-edit human review manifest."""
    scores = judge_scores or {}
    entries: list[ReviewEntry] = []
    for edit_id, category, lang, pacing_profile, duration_s, prompt in THIRTY_EDIT_SPECS:
        entries.append(
            ReviewEntry(
                edit_id=edit_id,
                category=category,
                language=lang,
                pacing_profile=pacing_profile,
                target_duration_s=duration_s,
                prompt=prompt,
                judge_overall_score=scores.get(edit_id),
            )
        )
    return entries


def write_manifest_jsonl(entries: Sequence[ReviewEntry], path: str | Path) -> Path:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as fh:
        for entry in entries:
            fh.write(json.dumps(entry.to_dict(), ensure_ascii=False) + "\n")
    return out


def read_manifest_jsonl(path: str | Path) -> list[ReviewEntry]:
    entries: list[ReviewEntry] = []
    with Path(path).open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                entries.append(ReviewEntry.from_dict(json.loads(line)))
    return entries


def write_manifest_csv(entries: Sequence[ReviewEntry], path: str | Path) -> Path:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(MANIFEST_COLUMNS))
        writer.writeheader()
        for entry in entries:
            row = entry.to_dict()
            writer.writerow({col: ("" if row.get(col) is None else row.get(col)) for col in MANIFEST_COLUMNS})
    return out


def read_manifest_csv(path: str | Path) -> list[ReviewEntry]:
    entries: list[ReviewEntry] = []
    with Path(path).open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            entries.append(ReviewEntry.from_dict(row))
    return entries


def _pairwise_accuracy(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    comparable = 0
    correct = 0
    for (x1, y1), (x2, y2) in itertools.combinations(zip(xs, ys), 2):
        if y1 == y2:
            continue
        comparable += 1
        if (x1 - x2) * (y1 - y2) > 0:
            correct += 1
    return round(correct / comparable, 4) if comparable else None


def compute_inter_rater_correlation(
    rater_a: Sequence[ReviewEntry],
    rater_b: Sequence[ReviewEntry],
) -> CorrelationSummary:
    """Compute Spearman rank correlation & pairwise agreement between two human raters."""
    by_id_a = {e.edit_id: e for e in rater_a if e.overall is not None}
    by_id_b = {e.edit_id: e for e in rater_b if e.overall is not None}
    common_ids = sorted(set(by_id_a) & set(by_id_b))

    scores_a = [float(by_id_a[eid].overall) for eid in common_ids]
    scores_b = [float(by_id_b[eid].overall) for eid in common_ids]
    rho = spearman(scores_a, scores_b) if len(common_ids) >= 2 else None
    pairwise = _pairwise_accuracy(scores_a, scores_b) if len(common_ids) >= 2 else None

    by_dim: dict[str, float | None] = {}
    for dim in RUBRIC_DIMENSIONS:
        pairs = [
            (getattr(by_id_a[eid], dim), getattr(by_id_b[eid], dim))
            for eid in common_ids
            if getattr(by_id_a[eid], dim) is not None and getattr(by_id_b[eid], dim) is not None
        ]
        by_dim[dim] = spearman([a for a, _ in pairs], [b for _, b in pairs]) if len(pairs) >= 2 else None

    trusted = len(common_ids) >= MIN_N and (rho or 0.0) >= MIN_RHO and (pairwise or 0.0) >= MIN_PAIRWISE
    reasoning = (
        f"inter-rater n={len(common_ids)} (min {MIN_N}), "
        f"ρ={rho} (min {MIN_RHO}), pairwise={pairwise} (min {MIN_PAIRWISE})"
    )
    return CorrelationSummary(
        n=len(common_ids),
        spearman_overall=rho,
        pairwise_accuracy=pairwise,
        spearman_by_dimension=by_dim,
        trusted=trusted,
        reasoning=reasoning,
    )


def compute_judge_correlation(
    rated_entries: Sequence[ReviewEntry],
) -> CorrelationSummary:
    """Compute Spearman rank correlation & pairwise accuracy between human ratings and judge scores."""
    valid = [e for e in rated_entries if e.overall is not None and e.judge_overall_score is not None]
    judge_scores = [float(e.judge_overall_score) for e in valid]
    human_scores = [float(e.overall) for e in valid]
    rho = spearman(judge_scores, human_scores) if len(valid) >= 2 else None
    pairwise = _pairwise_accuracy(judge_scores, human_scores) if len(valid) >= 2 else None

    by_dim: dict[str, float | None] = {}
    for dim in RUBRIC_DIMENSIONS:
        pairs = [
            (float(e.judge_overall_score), float(getattr(e, dim)))
            for e in valid
            if getattr(e, dim) is not None
        ]
        by_dim[dim] = spearman([a for a, _ in pairs], [b for _, b in pairs]) if len(pairs) >= 2 else None

    trusted = len(valid) >= MIN_N and (rho or 0.0) >= MIN_RHO and (pairwise or 0.0) >= MIN_PAIRWISE
    reasoning = (
        f"human-vs-judge n={len(valid)} (min {MIN_N}), "
        f"ρ={rho} (min {MIN_RHO}), pairwise={pairwise} (min {MIN_PAIRWISE})"
    )
    return CorrelationSummary(
        n=len(valid),
        spearman_overall=rho,
        pairwise_accuracy=pairwise,
        spearman_by_dimension=by_dim,
        trusted=trusted,
        reasoning=reasoning,
    )


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Generate MONTA 30-edit human review sheet (JSONL & CSV)")
    parser.add_argument("--out-dir", type=Path, default=Path("reports/human_review"))
    args = parser.parse_args()

    manifest = generate_review_manifest()
    jsonl_path = write_manifest_jsonl(manifest, args.out_dir / "review_manifest_30.jsonl")
    csv_path = write_manifest_csv(manifest, args.out_dir / "review_manifest_30.csv")
    print(json.dumps({"count": len(manifest), "jsonl": str(jsonl_path), "csv": str(csv_path)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
