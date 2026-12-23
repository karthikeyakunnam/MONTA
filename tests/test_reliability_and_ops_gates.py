"""
MONTA — Architecture, Reliability & Ops Gates Test Suite
=========================================================
Verifies:
1. Real Redis-backed CheckpointStore persistence across simulated worker restart
2. Idempotent duplicate-job protection (Redis distributed lock + lock release)
3. Concurrent multi-project execution without cross-project corruption
4. Redis outage graceful fallback (unreachable Redis URL)
5. Cancellation, retry, and crash recovery lifecycle
6. Media storage cleanup lifecycle (stale uploads & expired renders)
7. Zero misleading TODO stubs remaining in vision/ and models/ + ops config validity
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
import uuid
from pathlib import Path

import pytest
import yaml

from orchestration.state.checkpoints import CheckpointStore
from shared.storage_cleanup import StorageCleanupManager
from shared.task_persistence import RecoveryManager, TaskPersistence, TaskStage
from workers.tasks.pipeline_tasks import PipelineIdempotencyGuard

REPO_ROOT = Path(__file__).resolve().parents[1]
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")


# ---------------------------------------------------------------------------
# 1. Real Redis checkpoint persistence across simulated worker restart
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_redis_checkpoint_persists_across_worker_restart():
    ns = f"monta:test:restart:{uuid.uuid4().hex[:8]}"
    thread_id = f"proj_restart:{uuid.uuid4().hex[:8]}"
    worker_a = CheckpointStore(redis_url=REDIS_URL, namespace=ns)
    worker_b = CheckpointStore(redis_url=REDIS_URL, namespace=ns)
    try:
        saved_1 = await worker_a.save(
            thread_id,
            {"project_id": "proj_restart", "stage": "analyzing", "clips_done": 3},
            project_id="proj_restart",
            step="analyzing",
        )
        saved_2 = await worker_a.save(
            thread_id,
            {"project_id": "proj_restart", "stage": "rendering", "duration_s": 14.5},
            project_id="proj_restart",
            step="rendering",
        )
        assert worker_a.using_fallback is False

        # Simulate worker A crashing / exiting
        await worker_a.close()

        # Fresh worker B process connects to real local Redis and recovers latest state
        restored = await worker_b.load(thread_id)
        assert worker_b.using_fallback is False
        assert restored is not None
        assert restored["checkpoint_id"] == saved_2["checkpoint_id"]
        assert restored["step"] == "rendering"
        assert restored["state"]["duration_s"] == 14.5

        earlier = await worker_b.load(thread_id, checkpoint_id=saved_1["checkpoint_id"])
        assert earlier is not None
        assert earlier["step"] == "analyzing"
        assert earlier["state"]["clips_done"] == 3
    finally:
        await worker_b.delete(thread_id)
        await worker_a.close()
        await worker_b.close()


# ---------------------------------------------------------------------------
# 2. Idempotent duplicate-job protection
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_idempotent_duplicate_job_protection():
    ns = f"monta:test:lock:{uuid.uuid4().hex[:8]}"
    job_id = f"job_{uuid.uuid4().hex[:8]}"
    guard_a = PipelineIdempotencyGuard(redis_url=REDIS_URL, namespace=ns, ttl_seconds=60)
    guard_b = PipelineIdempotencyGuard(redis_url=REDIS_URL, namespace=ns, ttl_seconds=60)
    lock_key = guard_a.job_key(job_id)

    token_a = None
    try:
        token_a = await guard_a.acquire(lock_key)
        assert token_a is not None
        assert guard_a.using_fallback is False

        # Duplicate Celery delivery for the exact same job_id must be rejected
        token_b = await guard_b.acquire(lock_key)
        assert token_b is None

        # Wrong owner token cannot release worker A's lock
        assert await guard_b.release(lock_key, "forged-token") is False
        assert await guard_b.acquire(lock_key) is None

        # Proper owner releases lock; subsequent retry can now acquire
        assert await guard_a.release(lock_key, token_a) is True
        token_a = None

        token_retry = await guard_b.acquire(lock_key)
        assert token_retry is not None
        assert await guard_b.release(lock_key, token_retry) is True
    finally:
        if token_a is not None:
            await guard_a.release(lock_key, token_a)
        await guard_a.close()
        await guard_b.close()


# ---------------------------------------------------------------------------
# 3. Concurrent multi-project execution without cross-project corruption
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_concurrent_multi_project_isolation(tmp_path: Path):
    ns_cp = f"monta:test:multi_cp:{uuid.uuid4().hex[:8]}"
    ns_lock = f"monta:test:multi_lk:{uuid.uuid4().hex[:8]}"
    store = CheckpointStore(redis_url=REDIS_URL, namespace=ns_cp)
    guard = PipelineIdempotencyGuard(redis_url=REDIS_URL, namespace=ns_lock, ttl_seconds=60)

    projects = [f"proj_{i}_{uuid.uuid4().hex[:6]}" for i in range(6)]

    async def run_project(proj_id: str, idx: int) -> dict:
        job_id = f"job_{proj_id}"
        thread_id = f"{proj_id}:{job_id}"
        lock_key = guard.project_revision_key(proj_id, 1)
        token = await guard.acquire(lock_key)
        assert token is not None, f"Failed to acquire independent lock for {proj_id}"
        try:
            persistence = TaskPersistence(str(tmp_path / proj_id))
            ckpt = persistence.create(job_id, proj_id)
            for stage in (TaskStage.ANALYZING, TaskStage.STORY_DESIGN, TaskStage.RENDERING):
                ckpt.advance_to(stage, {"proj_marker": proj_id, "idx": idx})
                persistence.save(ckpt)
                await store.save(
                    thread_id,
                    {"project_id": proj_id, "job_id": job_id, "idx": idx, "stage": stage.value},
                    project_id=proj_id,
                    step=stage.value,
                )
                await asyncio.sleep(0.01)
            ckpt.mark_complete({"output": f"{proj_id}/final.mp4"})
            persistence.save(ckpt)
            await store.save(
                thread_id,
                {"project_id": proj_id, "job_id": job_id, "idx": idx, "stage": "complete"},
                project_id=proj_id,
                step="complete",
            )
            return {"project_id": proj_id, "thread_id": thread_id, "idx": idx}
        finally:
            await guard.release(lock_key, token)

    try:
        results = await asyncio.gather(*(run_project(pid, i) for i, pid in enumerate(projects)))
        assert len(results) == len(projects)

        for item in results:
            pid = item["project_id"]
            tid = item["thread_id"]
            latest = await store.load(tid)
            assert latest is not None
            assert latest["project_id"] == pid
            assert latest["state"]["project_id"] == pid
            assert latest["state"]["idx"] == item["idx"]
            assert latest["step"] == "complete"

            proj_cps = await store.list_checkpoints(project_id=pid)
            assert len(proj_cps) == 4
            assert all(cp["project_id"] == pid for cp in proj_cps)
    finally:
        for pid in projects:
            await store.delete(f"{pid}:job_{pid}")
        await store.close()
        await guard.close()


# ---------------------------------------------------------------------------
# 4. Redis outage graceful fallback
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_redis_outage_graceful_fallback():
    unreachable_url = "redis://127.0.0.1:1/0"
    store = CheckpointStore(redis_url=unreachable_url, namespace="monta:test:outage")
    guard = PipelineIdempotencyGuard(redis_url=unreachable_url, namespace="monta:test:outage_lock")
    try:
        saved = await store.save(
            "proj_outage:job_1",
            {"project_id": "proj_outage", "stage": "analyzing"},
            project_id="proj_outage",
            step="analyzing",
        )
        assert store.using_fallback is True
        loaded = await store.load("proj_outage:job_1")
        assert loaded is not None
        assert loaded["checkpoint_id"] == saved["checkpoint_id"]
        assert loaded["state"]["stage"] == "analyzing"

        # Idempotency guard also degrades cleanly to in-process lock
        key = guard.job_key(f"outage_job_{uuid.uuid4().hex[:8]}")
        tok1 = await guard.acquire(key)
        assert tok1 is not None
        assert guard.using_fallback is True
        assert await guard.acquire(key) is None
        assert await guard.release(key, tok1) is True
        tok2 = await guard.acquire(key)
        assert tok2 is not None
        assert await guard.release(key, tok2) is True
    finally:
        await store.close()
        await guard.close()


# ---------------------------------------------------------------------------
# 5. Cancellation, retry, and crash recovery
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_cancellation_retry_and_crash_recovery(tmp_path: Path):
    persistence = TaskPersistence(str(tmp_path / "ckpts"))
    recovery = RecoveryManager(persistence)

    # Case A: Crash during rendering -> resumable
    c_render = persistence.create("job_crash_render", "proj_1", max_attempts=3)
    c_render.advance_to(TaskStage.RENDERING, {"timeline_ir": "saved"})
    persistence.save(c_render)
    assessment = recovery.assess_recovery("job_crash_render")
    assert assessment["recoverable"] is True
    assert assessment["action"] == "resume"

    # Case B: Crash during early analyzing -> retry from beginning
    c_early = persistence.create("job_crash_early", "proj_2", max_attempts=3)
    c_early.advance_to(TaskStage.ANALYZING)
    persistence.save(c_early)
    assert recovery.assess_recovery("job_crash_early")["action"] == "retry"

    # Case C: Retry budget exhausted -> fail
    c_exhausted = persistence.create("job_exhausted", "proj_3", max_attempts=2)
    c_exhausted.attempt = 2
    c_exhausted.advance_to(TaskStage.RENDERING, {"timeline_ir": "saved"})
    persistence.save(c_exhausted)
    assert recovery.assess_recovery("job_exhausted")["action"] == "fail"

    # Case D: Cancelled / failed job is not retried as incomplete
    c_cancelled = persistence.create("job_cancelled", "proj_4", max_attempts=3)
    c_cancelled.mark_failed("Cancelled by user")
    persistence.save(c_cancelled)
    incomplete_ids = {c.task_id for c in persistence.list_incomplete()}
    assert "job_cancelled" not in incomplete_ids
    assert "job_crash_render" in incomplete_ids


# ---------------------------------------------------------------------------
# 6. Media storage cleanup lifecycle
# ---------------------------------------------------------------------------

def test_media_storage_cleanup_lifecycle(tmp_path: Path):
    storage_root = tmp_path / "storage"
    incoming = storage_root / ".incoming"
    renders = storage_root / "renders" / "proj_1"
    incoming.mkdir(parents=True)
    renders.mkdir(parents=True)

    stale_upload = incoming / "aborted_upload.part"
    stale_upload.write_bytes(b"x" * 4096)
    active_upload = incoming / "active_upload.part"
    active_upload.write_bytes(b"y" * 2048)

    orphan_tmp = storage_root / "orphan.tmp"
    orphan_tmp.write_bytes(b"z" * 1024)

    expired_render = renders / "old_render.mp4"
    expired_render.write_bytes(b"r" * 8192)
    fresh_render = renders / "fresh_render.mp4"
    fresh_render.write_bytes(b"f" * 4096)

    # Backdate stale files beyond TTL
    old_mtime = time.time() - 90000
    os.utime(stale_upload, (old_mtime, old_mtime))
    os.utime(orphan_tmp, (old_mtime, old_mtime))
    os.utime(expired_render, (old_mtime, old_mtime))

    mgr = StorageCleanupManager(
        storage_root=str(storage_root),
        stale_upload_ttl_seconds=3600.0,
        render_cache_ttl_seconds=86400.0,
    )

    stats = mgr.get_storage_stats()
    assert stats.stale_upload_bytes == 4096 + 1024
    assert stats.render_cache_bytes == 8192

    report = mgr.sweep_all()
    assert report.reclaimed_bytes == 4096 + 1024 + 8192
    assert not stale_upload.exists()
    assert not orphan_tmp.exists()
    assert not expired_render.exists()
    # Active / recent files must remain untouched
    assert active_upload.exists()
    assert fresh_render.exists()

    # Path confinement blocks traversal outside storage_root
    assert mgr._is_safe_path(storage_root / "renders" / "proj_1") is True
    assert mgr._is_safe_path(tmp_path / "outside.mp4") is False


# ---------------------------------------------------------------------------
# 7. Zero TODO stubs in vision/ & models/ + Ops configs validity
# ---------------------------------------------------------------------------

def test_zero_todo_stubs_in_vision_and_models():
    todo_pattern = re.compile(r"#\s*TODO\b", re.IGNORECASE)
    offenders: list[str] = []
    for folder in ("vision", "models"):
        base = REPO_ROOT / folder
        assert base.is_dir(), f"Expected directory {base} to exist"
        for py_file in sorted(base.rglob("*.py")):
            text = py_file.read_text(encoding="utf-8")
            if todo_pattern.search(text):
                offenders.append(str(py_file.relative_to(REPO_ROOT)))
    assert offenders == [], f"Found remaining TODO stubs: {offenders}"

    # Verify wrappers import cleanly
    from vision.opencv.motion_analysis import MotionAnalyzer
    from vision.opencv.quality_scoring import QualityScorer
    from vision.opencv.scene_detection import SceneDetector
    from vision.qwen_vl.model import QwenVLModel
    from vision.qwen_vl.inference import QwenVLInference
    from vision.gemini_vision.client import GeminiVisionClient
    from vision.gemini_vision.analysis import GeminiAnalysis
    from models.qwen3.loader import Qwen3Loader
    from models.qwen3.inference import Qwen3Inference
    from models.llama3.loader import Llama3Loader
    from models.llama3.inference import Llama3Inference

    assert all(
        cls is not None
        for cls in (
            MotionAnalyzer, QualityScorer, SceneDetector,
            QwenVLModel, QwenVLInference, GeminiVisionClient, GeminiAnalysis,
            Qwen3Loader, Qwen3Inference, Llama3Loader, Llama3Inference,
        )
    )


def test_ops_artifacts_prometheus_grafana_ci_and_backup_script():
    # Backup script exists & is executable
    backup_script = REPO_ROOT / "scripts" / "backup_restore.sh"
    assert backup_script.is_file()
    assert os.access(backup_script, os.X_OK)
    script_text = backup_script.read_text(encoding="utf-8")
    assert "pg_dump" in script_text and "pg_restore" in script_text

    # Prometheus config references alerts.yml with all 4 required alerts
    prom_cfg = yaml.safe_load((REPO_ROOT / "infra" / "prometheus" / "prometheus.yml").read_text())
    assert "alerts.yml" in prom_cfg.get("rule_files", [])

    alerts_cfg = yaml.safe_load((REPO_ROOT / "infra" / "prometheus" / "alerts.yml").read_text())
    alert_names = {
        rule["alert"]
        for group in alerts_cfg.get("groups", [])
        for rule in group.get("rules", [])
        if "alert" in rule
    }
    assert {"HighErrorRate", "SlowRenderP95", "QueueBacklog", "WorkerDown"}.issubset(alert_names)

    # Grafana dashboard JSON is valid and contains key operational panels
    dashboard = json.loads((REPO_ROOT / "infra" / "grafana" / "dashboards" / "monta-overview.json").read_text())
    assert dashboard["uid"] == "monta-overview"
    assert len(dashboard.get("panels", [])) >= 5

    # CI workflow includes Alembic migration check, backend tests, frontend build, and rollback job
    ci_cfg = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text())
    jobs = ci_cfg.get("jobs", {})
    assert "alembic-migration-check" in jobs
    assert "backend-tests" in jobs
    assert "frontend-build" in jobs
    assert "deployment-rollback" in jobs
