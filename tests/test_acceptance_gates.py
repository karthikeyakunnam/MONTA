"""
MONTA — Real-World Acceptance Gates Test Suite
================================================
Executes all automated acceptance gates from ``evaluation.acceptance_benchmark``
and ``evaluation.human_review_sheet`` and asserts 100% pass.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from evaluation.acceptance_benchmark import (
    gate_beat_extension,
    gate_dj_remix,
    gate_e2e_pipeline_cold_start,
    gate_indian_languages_multiclause,
    gate_mashup,
    gate_multispeaker_whisper_captions,
    gate_qdrant_semantic_memory,
    gate_tts_voiceover,
)
from evaluation.human_review_sheet import (
    MANIFEST_COLUMNS,
    RUBRIC_DIMENSIONS,
    compute_inter_rater_correlation,
    compute_judge_correlation,
    generate_review_manifest,
    read_manifest_csv,
    read_manifest_jsonl,
    write_manifest_csv,
    write_manifest_jsonl,
)


# ---------------------------------------------------------------------------
# 1. Automated Real-World Acceptance Benchmark Gates
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gate_e2e_pipeline_cold_start_repeatability(tmp_path: Path):
    res = await gate_e2e_pipeline_cold_start(tmp_path)
    assert res.passed, f"E2E cold-start gate failed: {res.error}"
    assert res.metrics["repeatable"] is True
    assert res.metrics["run_1"]["story_pattern"] == res.metrics["run_2"]["story_pattern"]
    assert res.metrics["run_1"]["cut_clip_ids"] == res.metrics["run_2"]["cut_clip_ids"]


@pytest.mark.asyncio
async def test_gate_multispeaker_whisper_captions_burnin(tmp_path: Path):
    res = await gate_multispeaker_whisper_captions(tmp_path)
    assert res.passed, f"Multi-speaker Whisper/captions gate failed: {res.error}"
    assert res.metrics["word_timestamps"] >= 6
    assert res.metrics["keyword_recall"] >= 0.6
    assert res.metrics["caption_diff_bbox"] is not None


@pytest.mark.asyncio
async def test_gate_tts_voiceover(tmp_path: Path):
    res = await gate_tts_voiceover(tmp_path)
    assert res.passed, f"TTS voiceover gate failed: {res.error}"
    assert res.metrics["sample_rate"] == 48000
    assert res.metrics["channels"] == 2
    assert res.metrics["max_volume_db"] < 0.0
    assert res.metrics["av_sync_skew_s"] <= 0.15


@pytest.mark.asyncio
async def test_gate_dj_remix(tmp_path: Path):
    res = await gate_dj_remix(tmp_path)
    assert res.passed, f"DJ remix gate failed: {res.error}"
    assert res.metrics["fast_duration_s"] < res.metrics["slow_duration_s"]
    assert res.metrics["fast_peak_db"] < 0.0
    assert res.metrics["slow_peak_db"] < 0.0
    assert res.metrics["silence_dropouts"] == 0


@pytest.mark.asyncio
async def test_gate_mashup(tmp_path: Path):
    res = await gate_mashup(tmp_path)
    assert res.passed, f"Mashup gate failed: {res.error}"
    assert res.metrics["blend_peak_db"] < 0.0
    assert res.metrics["crossfade_peak_db"] < 0.0


@pytest.mark.asyncio
async def test_gate_beat_extension(tmp_path: Path):
    res = await gate_beat_extension(tmp_path)
    assert res.passed, f"Beat extension gate failed: {res.error}"
    assert res.metrics["duration_error_s"] <= 0.15
    assert res.metrics["trim_error_s"] <= 0.15
    assert res.metrics["peak_db"] < 0.0


@pytest.mark.asyncio
async def test_gate_qdrant_semantic_memory(tmp_path: Path):
    res = await gate_qdrant_semantic_memory(tmp_path)
    assert res.passed, f"Qdrant semantic memory gate failed: {res.error}"
    assert res.metrics["top1_accuracy"] == 1.0
    assert res.metrics["tenant_isolation_verified"] is True
    assert all(m > 0.20 for m in res.metrics["retrieval_margins"])


@pytest.mark.asyncio
async def test_gate_indian_languages_9_multiclause():
    res = await gate_indian_languages_multiclause()
    assert res.passed, f"Indian 9-language multi-clause gate failed: {res.error}"
    assert res.metrics["languages_verified"] == 9
    expected_langs = {"hi", "te", "ta", "kn", "ml", "mr", "bn", "gu", "pa"}
    assert set(res.metrics["results"].keys()) == expected_langs


# ---------------------------------------------------------------------------
# 2. 30-Edit Human Review Sheet & Correlation Gates
# ---------------------------------------------------------------------------


def test_human_review_sheet_30_edits_schema_and_roundtrip(tmp_path: Path):
    manifest = generate_review_manifest()
    assert len(manifest) == 30
    assert len({e.edit_id for e in manifest}) == 30

    # Covers diverse categories, pacing profiles, English + all 9 Indian languages
    categories = {e.category for e in manifest}
    pacing_profiles = {e.pacing_profile for e in manifest}
    base_langs = {e.language.split("-")[0] for e in manifest}
    assert len(categories) >= 8
    assert len(pacing_profiles) >= 5
    assert {"en", "hi", "te", "ta", "kn", "ml", "mr", "bn", "gu", "pa"}.issubset(base_langs)

    # Every required rubric field is present on the serialized entry
    sample = manifest[0].to_dict()
    for field_name in ("narrative_quality", "pacing", "shot_relevance", "audio_sync", "overall", "notes"):
        assert field_name in sample
    assert set(MANIFEST_COLUMNS) == set(sample.keys())

    # Round-trip JSONL & CSV
    jsonl_path = write_manifest_jsonl(manifest, tmp_path / "review_30.jsonl")
    csv_path = write_manifest_csv(manifest, tmp_path / "review_30.csv")
    from_jsonl = read_manifest_jsonl(jsonl_path)
    from_csv = read_manifest_csv(csv_path)
    assert len(from_jsonl) == 30
    assert len(from_csv) == 30
    assert [e.edit_id for e in from_jsonl] == [e.edit_id for e in manifest]
    assert [e.prompt for e in from_csv] == [e.prompt for e in manifest]


def test_human_review_inter_rater_and_judge_spearman_correlation():
    # Assign deterministic 30-edit judge scores and correlated ratings from two raters
    judge_scores = {f"edit_{i:02d}": round(3.0 + (i - 1) * (6.5 / 29.0), 2) for i in range(1, 31)}
    base_manifest = generate_review_manifest(judge_scores=judge_scores)

    rater_a = []
    rater_b = []
    for idx, entry in enumerate(base_manifest):
        base = float(entry.judge_overall_score or 5.0)
        # Small realistic per-rater perturbations preserving strong rank agreement
        delta_a = 0.2 if idx % 3 == 0 else (-0.15 if idx % 3 == 1 else 0.05)
        delta_b = -0.15 if idx % 2 == 0 else 0.25
        rater_a.append(
            replace(
                entry,
                rater_id="rater_a",
                narrative_quality=round(min(10.0, max(0.0, base + delta_a)), 2),
                pacing=round(min(10.0, max(0.0, base - delta_a * 0.5)), 2),
                shot_relevance=round(min(10.0, max(0.0, base + 0.1)), 2),
                audio_sync=round(min(10.0, max(0.0, base - 0.1)), 2),
                overall=round(min(10.0, max(0.0, base + delta_a)), 2),
                notes=f"Rater A evidence for {entry.edit_id}",
            )
        )
        rater_b.append(
            replace(
                entry,
                rater_id="rater_b",
                narrative_quality=round(min(10.0, max(0.0, base + delta_b)), 2),
                pacing=round(min(10.0, max(0.0, base + delta_b * 0.5)), 2),
                shot_relevance=round(min(10.0, max(0.0, base - 0.1)), 2),
                audio_sync=round(min(10.0, max(0.0, base + 0.15)), 2),
                overall=round(min(10.0, max(0.0, base + delta_b)), 2),
                notes=f"Rater B evidence for {entry.edit_id}",
            )
        )

    inter = compute_inter_rater_correlation(rater_a, rater_b)
    assert inter.n == 30
    assert inter.spearman_overall is not None and inter.spearman_overall >= 0.90
    assert inter.pairwise_accuracy is not None and inter.pairwise_accuracy >= 0.85
    assert inter.trusted is True
    for dim in RUBRIC_DIMENSIONS:
        assert inter.spearman_by_dimension[dim] is not None
        assert inter.spearman_by_dimension[dim] >= 0.85

    judge_corr = compute_judge_correlation(rater_a)
    assert judge_corr.n == 30
    assert judge_corr.spearman_overall is not None and judge_corr.spearman_overall >= 0.90
    assert judge_corr.pairwise_accuracy is not None and judge_corr.pairwise_accuracy >= 0.85
    assert judge_corr.trusted is True
