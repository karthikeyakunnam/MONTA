"""
Tests for MONTA security hardening, tenant isolation, Redis shared infrastructure,
CI/K8s manifests, and concurrent pipeline stress.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

# Ensure backend/ is importable as `app.*` just like when uvicorn runs
BACKEND_DIR = str(Path(__file__).resolve().parents[1] / "backend")
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app.core import security  # noqa: E402
from memory.narrative_memory import (  # noqa: E402
    InMemoryNarrativeStore,
    InMemoryPreferenceStore,
    NarrativeLearner,
)
from orchestration.agents.intelligence import (  # noqa: E402
    FFmpegMediaBackend,
    MediaToolError,
    RedisIntelligenceCache,
    VideoIntelligenceTeam,
)
from orchestration.agents.intelligence.fusion import fuse  # noqa: E402
from orchestration.agents.intelligence.media import check_input_path  # noqa: E402
from orchestration.agents.intelligence.signals import compute_signals  # noqa: E402
from services.context_composer import ContextComposer  # noqa: E402
from services.edit_executor.compiler import FFmpegCommand, FFmpegCompiler  # noqa: E402
from services.edit_executor.executor import FFmpegExecutor, FFmpegSecurityError  # noqa: E402
from services.prompt_engine.lexical_extractor import LexicalIntentExtractor  # noqa: E402
from shared.contracts.clip import TechnicalMetadata  # noqa: E402
from shared.contracts.memory import NarrativeMemoryRecord  # noqa: E402
from shared.contracts.timeline import AspectRatio, ScaleMode, TimelineIR, TimelineSegmentIR  # noqa: E402
from shared.contracts.vocab import Genre, Pace  # noqa: E402
from shared.providers.ratelimit import RedisRateLimiter  # noqa: E402
from tests.conftest import SyntheticMediaBackend, gym_clips, metadata_for, synthetic_frames  # noqa: E402


# ---------------------------------------------------------------------------
# 1. API Auth & Per-User Sliding-Window Rate Limiter
# ---------------------------------------------------------------------------

def test_hmac_jwt_roundtrip_and_rejection():
    secret = "super-secret-signing-key"
    token = security.create_access_token("alice", secret=secret, ttl_s=60, now=1_000.0)
    claims = security.verify_access_token(token, secret=secret, now=1_030.0)
    assert claims["sub"] == "alice"

    # Expired token rejected
    with pytest.raises(ValueError, match="expired"):
        security.verify_access_token(token, secret=secret, now=1_061.0)

    # Wrong secret / tampered signature rejected
    with pytest.raises(ValueError, match="signature"):
        security.verify_access_token(token, secret="wrong-secret", now=1_030.0)


def test_api_key_verification():
    assert security.verify_api_key("key-alpha", ("key-alpha", "key-beta"))
    assert not security.verify_api_key("key-gamma", ("key-alpha", "key-beta"))
    assert not security.verify_api_key("", ("key-alpha",))


def test_sliding_window_rate_limiter_per_user_and_recovery():
    now = [100.0]
    limiter = security.SlidingWindowRateLimiter(max_requests=2, window_s=10.0, clock=lambda: now[0])

    r1 = limiter.allow("user:alice")
    r2 = limiter.allow("user:alice")
    r3 = limiter.allow("user:alice")
    bob = limiter.allow("user:bob")

    assert r1.allowed and r1.remaining == 1
    assert r2.allowed and r2.remaining == 0
    assert not r3.allowed and r3.remaining == 0 and r3.retry_after_s > 0
    assert bob.allowed and bob.remaining == 1

    # Advance past sliding window
    now[0] = 111.0
    r4 = limiter.allow("user:alice")
    assert r4.allowed and r4.remaining == 1


@pytest.mark.asyncio
async def test_security_middleware_opt_in_auth_and_rate_limiting(monkeypatch):
    test_app = FastAPI()

    @test_app.middleware("http")
    async def _sec(request, call_next):
        return await security.security_middleware(request, call_next)

    @test_app.get("/")
    async def _root():
        return {"ok": True}

    @test_app.get("/api/v1/metrics")
    async def _metrics():
        return {"metrics": True}

    @test_app.get("/api/v1/protected")
    async def _protected(user: str = security.Depends(security.require_authenticated_user)):
        return {"user": user}

    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Default (MONTA_AUTH_ENABLED=false): open access
        monkeypatch.setenv("MONTA_AUTH_ENABLED", "false")
        monkeypatch.delenv("MONTA_RATE_LIMIT_ENABLED", raising=False)
        resp = await client.get("/api/v1/protected")
        assert resp.status_code == 200

        # Opt-in enabled: unauthenticated requests rejected with 401
        monkeypatch.setenv("MONTA_AUTH_ENABLED", "true")
        monkeypatch.setenv("MONTA_API_KEYS", "monta-test-key-123")
        monkeypatch.setenv("MONTA_JWT_SECRET", "jwt-test-secret")
        monkeypatch.setattr(
            security, "rate_limiter", security.SlidingWindowRateLimiter(max_requests=2, window_s=60.0)
        )

        # Public endpoints remain accessible
        assert (await client.get("/")).status_code == 200
        assert (await client.get("/api/v1/metrics")).status_code == 200

        # Missing credentials -> 401
        assert (await client.get("/api/v1/protected")).status_code == 401
        # Bad API key -> 401
        assert (await client.get("/api/v1/protected", headers={"X-API-Key": "wrong"})).status_code == 401

        # Valid API key -> 200
        ok_key = await client.get(
            "/api/v1/protected",
            headers={"X-API-Key": "monta-test-key-123", "X-MONTA-User": "creator-1"},
        )
        assert ok_key.status_code == 200
        assert ok_key.json() == {"user": "creator-1"}
        assert ok_key.headers["X-RateLimit-Limit"] == "2"

        # Valid Bearer JWT -> 200 for a different user
        token = security.create_access_token("creator-2", secret="jwt-test-secret", ttl_s=120)
        r1 = await client.get("/api/v1/protected", headers={"Authorization": f"Bearer {token}"})
        r2 = await client.get("/api/v1/protected", headers={"Authorization": f"Bearer {token}"})
        r3 = await client.get("/api/v1/protected", headers={"Authorization": f"Bearer {token}"})
        assert r1.status_code == 200 and r1.json() == {"user": "creator-2"}
        assert r2.status_code == 200
        assert r3.status_code == 429
        assert r3.headers["X-RateLimit-Remaining"] == "0"
        assert int(r3.headers["Retry-After"]) >= 1


# ---------------------------------------------------------------------------
# 2. Tenant Isolation in ContextComposer
# ---------------------------------------------------------------------------

def _mem_record(i: int, *, user: str, genre: Genre = Genre.FITNESS, pattern: str = "transformation"):
    return NarrativeMemoryRecord(
        record_id=f"rec-{user}-{i}",
        project_id=f"proj-{user}-{i}",
        user_id=user,
        project_type=genre,
        story_pattern=pattern,
        pace=Pace.FAST,
        engagement_score=9.0,
        completion_rate=8.5,
        user_rating=9.0,
    )


@pytest.mark.asyncio
async def test_context_composer_tenant_isolation_compose_and_enrich():
    records = [
        _mem_record(1, user="alice", genre=Genre.FITNESS),
        _mem_record(2, user="bob", genre=Genre.FITNESS),
        _mem_record(3, user="charlie", genre=Genre.TRAVEL, pattern="travel"),
        _mem_record(4, user="alice", genre=Genre.TRAVEL, pattern="travel"),
    ]
    store = InMemoryNarrativeStore(records)
    composer = ContextComposer(
        memory=store,
        preferences=InMemoryPreferenceStore(),
        learner=NarrativeLearner(store),
        pattern_ids=["transformation", "travel"],
    )
    clips = [metadata_for(c) for c in gym_clips()]

    # Alice sees ONLY Alice's fitness projects, never Bob's
    intent_fit = LexicalIntentExtractor().extract("intense gym reel")
    pack_alice = await composer.compose(project_id="p-new", user_id="alice", intent=intent_fit, clips=clips)
    assert pack_alice.previous_successful_projects
    assert all(r.user_id == "alice" for r in pack_alice.previous_successful_projects)
    assert all("bob" not in r.project_id for r in pack_alice.previous_successful_projects)

    # New user dave sees NO foreign projects at all
    pack_dave = await composer.compose(project_id="p-dave", user_id="dave", intent=intent_fit, clips=clips)
    assert pack_dave.previous_successful_projects == ()

    # Genre change during enrich_with_footage also isolates by owner
    intent_travel = LexicalIntentExtractor().extract("travel trip vacation vlog")
    enriched_alice = await composer.enrich_with_footage(pack_alice, intent_travel, {})
    assert enriched_alice.previous_successful_projects
    assert all(r.user_id == "alice" for r in enriched_alice.previous_successful_projects)
    assert all("charlie" not in r.project_id for r in enriched_alice.previous_successful_projects)


# ---------------------------------------------------------------------------
# 3. FFmpeg Security Hardening
# ---------------------------------------------------------------------------

def _make_timeline(paths: list[str], *, seg_duration_ms: int = 3000) -> TimelineIR:
    segs = []
    t = 0
    for idx, p in enumerate(paths):
        segs.append(
            TimelineSegmentIR(
                segment_id=f"seg_{idx}",
                clip_id=f"clip_{idx}",
                source_path=p,
                source_in_ms=0,
                source_out_ms=seg_duration_ms,
                timeline_start_ms=t,
                timeline_end_ms=t + seg_duration_ms,
            )
        )
        t += seg_duration_ms
    return TimelineIR(
        project_id="sec-test",
        width=1280,
        height=720,
        fps=30.0,
        aspect_ratio=AspectRatio.LANDSCAPE_16_9,
        scale_mode=ScaleMode.FIT,
        video_segments=tuple(segs),
        total_duration_ms=t,
    )


def test_ffmpeg_compiler_protocol_whitelist_per_input_and_root_sandbox(tmp_path: Path):
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()

    clip_a = allowed / "a.mp4"
    clip_b = allowed / "b.mp4"
    secret = outside / "secret.mp4"
    clip_a.write_bytes(b"fake-mp4-a")
    clip_b.write_bytes(b"fake-mp4-b")
    secret.write_bytes(b"secret")

    escaping_symlink = allowed / "escape.mp4"
    escaping_symlink.symlink_to(secret)

    compiler = FFmpegCompiler(allowed_media_roots=[allowed], max_clip_duration_s=10.0)
    cmd = compiler.compile(_make_timeline([str(clip_a), str(clip_b)]), tmp_path / "out.mp4", force_cpu=True)

    # Every -i input must be preceded by -protocol_whitelist file,pipe
    argv = cmd.argv
    i_indices = [idx for idx, tok in enumerate(argv) if tok == "-i"]
    assert len(i_indices) == 2
    for idx in i_indices:
        assert argv[idx - 2 : idx] == ("-protocol_whitelist", "file,pipe")

    # Symlink escaping allowed root is rejected
    with pytest.raises(ValueError, match="outside allowed media roots"):
        compiler.compile(_make_timeline([str(escaping_symlink)]), tmp_path / "out.mp4")

    # URL scheme rejected
    with pytest.raises(ValueError, match="Unsafe FFmpeg input"):
        compiler.compile(_make_timeline(["http://evil.example/video.mp4"]), tmp_path / "out.mp4")

    # Clip exceeding max_clip_duration_s rejected
    with pytest.raises(ValueError, match="exceeds max_clip_duration_s"):
        compiler.compile(_make_timeline([str(clip_a)], seg_duration_ms=15_000), tmp_path / "out.mp4")


@pytest.mark.asyncio
async def test_ffmpeg_executor_enforces_whitelist_roots_and_duration(tmp_path: Path):
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()
    secret = outside / "secret.mp4"
    secret.write_bytes(b"x")
    link = allowed / "link.mp4"
    link.symlink_to(secret)

    executor = FFmpegExecutor(allowed_media_roots=[allowed], max_duration_s=10.0)

    # Missing -protocol_whitelist
    bad_cmd = FFmpegCommand(
        argv=("ffmpeg", "-y", "-i", str(link), str(tmp_path / "out.mp4")),
        input_files=(str(link),),
        output_path=str(tmp_path / "out.mp4"),
        expected_duration_s=3.0,
        filter_graph="",
        encoder_used="libx264",
    )
    with pytest.raises(FFmpegSecurityError, match="protocol_whitelist"):
        await executor.execute(bad_cmd)

    # Symlink escaping allowed root
    escape_cmd = FFmpegCommand(
        argv=("ffmpeg", "-y", "-protocol_whitelist", "file,pipe", "-i", str(link), str(tmp_path / "out.mp4")),
        input_files=(str(link),),
        output_path=str(tmp_path / "out.mp4"),
        expected_duration_s=3.0,
        filter_graph="",
        encoder_used="libx264",
    )
    with pytest.raises(FFmpegSecurityError, match="outside allowed media roots"):
        await executor.execute(escape_cmd)

    # Duration exceeding max_duration_s
    valid_file = allowed / "ok.mp4"
    valid_file.write_bytes(b"x")
    long_cmd = FFmpegCommand(
        argv=("ffmpeg", "-y", "-protocol_whitelist", "file,pipe", "-i", str(valid_file), str(tmp_path / "out.mp4")),
        input_files=(str(valid_file),),
        output_path=str(tmp_path / "out.mp4"),
        expected_duration_s=30.0,
        filter_graph="",
        encoder_used="libx264",
    )
    with pytest.raises(FFmpegSecurityError, match="exceeds limit"):
        await executor.execute(long_cmd)


@pytest.mark.asyncio
async def test_media_backend_rejects_symlinks_and_excessive_duration(tmp_path: Path):
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    real_file = allowed / "clip.mp4"
    real_file.write_bytes(b"data")
    sym = allowed / "sym.mp4"
    sym.symlink_to(real_file)

    with pytest.raises(MediaToolError, match="symlink"):
        check_input_path(str(sym), (allowed.resolve(),))
    with pytest.raises(MediaToolError, match="non-file"):
        check_input_path("https://example.com/a.mp4", (allowed.resolve(),))

    backend = FFmpegMediaBackend(allowed_roots=(str(allowed),), max_duration_s=5.0)
    too_long = TechnicalMetadata(
        clip_id="c-long",
        path=str(real_file),
        duration_s=12.0,
        fps=30.0,
        width=1280,
        height=720,
        codec="h264",
        has_audio=True,
        file_size_bytes=4,
        fingerprint="fp",
    )
    with pytest.raises(MediaToolError, match="exceeds limit"):
        await backend.sample_luma(too_long)


# ---------------------------------------------------------------------------
# 4. Redis Shared Infrastructure (Cache + Rate Limiter with Local Fallback)
# ---------------------------------------------------------------------------

class _FakeAsyncRedis:
    def __init__(self, *, fail: bool = False):
        self.fail = fail
        self.store: dict[str, tuple[str, int | None]] = {}
        self.zsets: dict[str, list[tuple[int, str]]] = {}

    async def get(self, key: str):
        if self.fail:
            raise ConnectionError("redis down")
        item = self.store.get(key)
        return item[0] if item else None

    async def set(self, key: str, value: str, ex: int | None = None):
        if self.fail:
            raise ConnectionError("redis down")
        self.store[key] = (value, ex)

    async def delete(self, key: str):
        if self.fail:
            raise ConnectionError("redis down")
        self.store.pop(key, None)
        self.zsets.pop(key, None)

    async def eval(self, _script: str, _numkeys: int, key: str, now_ms: int, window_ms: int, max_req: int, cost: int, prefix: str):
        if self.fail:
            raise ConnectionError("redis down")
        cutoff = now_ms - window_ms
        entries = [(ts, m) for ts, m in self.zsets.get(key, []) if ts > cutoff]
        if len(entries) + cost > max_req:
            retry_ms = max(0, entries[0][0] + window_ms - now_ms) if entries else window_ms
            self.zsets[key] = entries
            return [0, max(0, max_req - len(entries)), retry_ms]
        for i in range(cost):
            entries.append((now_ms, f"{prefix}:{i}"))
        self.zsets[key] = entries
        return [1, max(0, max_req - len(entries)), 0]


@pytest.mark.asyncio
async def test_redis_intelligence_cache_roundtrip_ttl_and_resilience():
    meta = TechnicalMetadata(
        clip_id="c1", path="/x.mp4", duration_s=4.0, fps=30.0, width=1280, height=720,
        codec="h264", has_audio=True, file_size_bytes=100, fingerprint="fp-1",
    )
    ci = fuse(meta, compute_signals(synthetic_frames("action"), 4.0), None, vision_model=None)

    fake = _FakeAsyncRedis()
    cache = RedisIntelligenceCache(redis_client=fake, ttl_s=1800)
    await cache.put("fp-1|v1", ci)
    stored_key = cache._redis_key("fp-1|v1")
    assert fake.store[stored_key][1] == 1800
    assert await cache.get("fp-1|v1") == ci
    assert await cache.get("missing") is None

    # Corrupted payload degrades cleanly to cache miss
    fake.store[stored_key] = ("{bad json", 1800)
    assert await cache.get("fp-1|v1") is None

    # Redis outage degrades cleanly instead of raising
    fake.fail = True
    assert await cache.get("fp-1|v1") is None
    await cache.put("fp-1|v1", ci)


@pytest.mark.asyncio
async def test_redis_rate_limiter_distributed_and_local_fallback():
    now = [1000.0]
    fake = _FakeAsyncRedis()
    limiter = RedisRateLimiter(max_requests=2, window_s=10.0, redis_client=fake, clock=lambda: now[0])

    d1 = await limiter.allow("provider:gemini")
    d2 = await limiter.allow("provider:gemini")
    d3 = await limiter.allow("provider:gemini")
    assert d1.allowed and d1.backend == "redis" and d1.remaining == 1
    assert d2.allowed and d2.backend == "redis" and d2.remaining == 0
    assert not d3.allowed and d3.backend == "redis"

    # Simulate Redis failure -> seamless fallback to local asyncio sliding window
    fake.fail = True
    f1 = await limiter.allow("provider:qwen")
    f2 = await limiter.allow("provider:qwen")
    f3 = await limiter.allow("provider:qwen")
    assert f1.allowed and f1.backend == "local" and f1.remaining == 1
    assert f2.allowed and f2.backend == "local" and f2.remaining == 0
    assert not f3.allowed and f3.backend == "local"

    # Acquire waits/returns False on timeout when exhausted
    timed_out = await limiter.acquire("provider:qwen", timeout_s=0.05)
    assert not timed_out.allowed


# ---------------------------------------------------------------------------
# 5. Concurrent Pipeline Stress Test & Infra Manifest Sanity
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_concurrent_multi_tenant_pipeline_stress(tmp_path: Path):
    users = ["tenant_a", "tenant_b", "tenant_c", "tenant_d"]
    records = [_mem_record(i, user=u) for u in users for i in range(3)]
    store = InMemoryNarrativeStore(records)
    composer = ContextComposer(
        memory=store,
        preferences=InMemoryPreferenceStore(),
        learner=NarrativeLearner(store),
        pattern_ids=["transformation", "fitness_reel"],
    )
    clips = gym_clips()[:2]
    metas = [metadata_for(c) for c in clips]
    fake_redis = _FakeAsyncRedis()
    cache = RedisIntelligenceCache(redis_client=fake_redis, ttl_s=600)
    team = VideoIntelligenceTeam(
        SyntheticMediaBackend({c.clip_id: ("action", 4.0) for c in clips}),
        cache=cache,
    )
    limiter = RedisRateLimiter(max_requests=100, window_s=60.0, redis_client=fake_redis)
    compiler = FFmpegCompiler(max_clip_duration_s=120.0)

    async def run_one(idx: int) -> None:
        user = users[idx % len(users)]
        decision = await limiter.allow(f"pipeline:{user}")
        assert decision.allowed

        intent = LexicalIntentExtractor().extract("fast aggressive gym reel for tiktok")
        pack = await composer.compose(project_id=f"proj-{idx}", user_id=user, intent=intent, clips=metas)
        assert all(r.user_id == user for r in pack.previous_successful_projects)

        intel = await team.analyze(metas[idx % len(metas)])
        assert intel.usable

        cmd = compiler.compile(
            _make_timeline([f"/media/clip_{idx}.mp4"], seg_duration_ms=2000),
            tmp_path / f"render_{idx}.mp4",
            force_cpu=True,
        )
        assert "-protocol_whitelist" in cmd.argv

    await asyncio.gather(*(run_one(i) for i in range(24)))


def test_ci_monitoring_and_kubernetes_manifests_exist():
    root = Path(__file__).resolve().parents[1]
    required = [
        root / ".github/workflows/ci.yml",
        root / "infra/prometheus/prometheus.yml",
        root / "infra/kubernetes/namespace.yaml",
        root / "infra/kubernetes/backend-deployment.yaml",
        root / "infra/kubernetes/worker-deployment.yaml",
        root / "infra/kubernetes/frontend-deployment.yaml",
        root / "infra/kubernetes/services.yaml",
    ]
    for path in required:
        assert path.is_file() and path.stat().st_size > 0, f"missing manifest: {path}"
    compose = (root / "docker-compose.yml").read_text(encoding="utf-8")
    assert "prometheus:" in compose and "grafana:" in compose
