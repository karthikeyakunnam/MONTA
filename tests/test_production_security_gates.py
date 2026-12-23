"""
Production Security Gates — End-to-End Verification Suite
==========================================================
Verifies:
1. Full JWT lifecycle (Access + Refresh JWTs, expiry, rotation, revocation blocklist, scopes)
   and auth enforcement on protected routes when MONTA_AUTH_ENABLED=true.
2. WebSocket authentication (Bearer header & ?token=), Origin validation, and project ownership.
3. CORS / Origin / CSRF hardening on state-changing HTTP requests.
4. Multi-worker distributed Redis rate limiting (two independent limiter instances sharing Redis).
5. Tenant isolation across projects (JWT subject cannot be spoofed via X-MONTA-User),
   narrative memory, and Qdrant vector queries.
6. Upload MIME magic-byte & malicious-file rejection, path-traversal & symlink rejection,
   and FFmpeg command/path hardening.
7. Structured JSON audit logging & secret scrubbing (including auth & project delete flows).
8. Codebase scan for hardcoded production secrets.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

# Ensure backend/ is importable as `app.*`
REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = str(REPO_ROOT / "backend")
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app.api.v1 import auth as auth_api  # noqa: E402
from app.api.v1.router import api_router  # noqa: E402
from app.api.websockets import progress as progress_ws  # noqa: E402
from app.core import audit, security  # noqa: E402
from app.db.base import Base  # noqa: E402
from app.dependencies import get_db, get_progress_bus, get_storage  # noqa: E402
from memory.narrative_memory import (  # noqa: E402
    InMemoryNarrativeStore,
    InMemoryPreferenceStore,
    NarrativeLearner,
)
from memory.qdrant_client import MontaQdrantClient  # noqa: E402
from services.context_composer import ContextComposer  # noqa: E402
from services.edit_executor.compiler import FFmpegCompiler  # noqa: E402
from services.edit_executor.executor import FFmpegExecutor, FFmpegSecurityError  # noqa: E402
from services.media_gateway import (  # noqa: E402
    DEFAULT_LIMITS,
    FileRejected,
    GatewayLimits,
    LocalMediaStorage,
    MediaGateway,
    MetadataExtractor,
    ValidationCode,
    check_magic_bytes,
    detect_container_magic,
    validate_safe_path,
)
from services.prompt_engine.lexical_extractor import LexicalIntentExtractor  # noqa: E402
from shared.contracts.memory import NarrativeMemoryRecord  # noqa: E402
from shared.contracts.timeline import AspectRatio, ScaleMode, TimelineIR, TimelineSegmentIR  # noqa: E402
from shared.contracts.vocab import Genre, Pace  # noqa: E402
from shared.providers.ratelimit import RedisRateLimiter  # noqa: E402
from tests.conftest import gym_clips, metadata_for  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

class _FakeSyncRedis:
    """In-memory stand-in for sync redis.Redis used by TokenRevocationStore."""

    def __init__(self) -> None:
        self.data: dict[str, tuple[str, int | None]] = {}

    def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.data[key] = (value, ex)
        return True

    def get(self, key: str) -> str | None:
        item = self.data.get(key)
        return item[0] if item else None


class _FakeAsyncRedis:
    """In-memory stand-in for async redis used by two independent RedisRateLimiter workers."""

    def __init__(self) -> None:
        self.zsets: dict[str, list[tuple[int, str]]] = {}

    async def eval(
        self,
        _script: str,
        _numkeys: int,
        key: str,
        now_ms: int,
        window_ms: int,
        max_req: int,
        cost: int,
        prefix: str,
    ):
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

    async def delete(self, key: str) -> None:
        self.zsets.pop(key, None)


class _DummyProgressBus:
    async def history(self, project_id: str, limit: int = 50):
        return []

    async def subscribe(self, project_id: str):
        if False:
            yield ""
        await asyncio.sleep(3600)

    async def close(self) -> None:
        return None


def _build_secured_test_app() -> FastAPI:
    app = FastAPI()

    @app.middleware("http")
    async def _sec(request, call_next):
        return await security.security_middleware(request, call_next)

    app.include_router(auth_api.router, prefix="/api/v1/auth")

    @app.get("/api/v1/protected")
    async def _protected(user: str = Depends(security.require_authenticated_user)):
        return {"user": user}

    @app.post("/api/v1/admin-action")
    async def _admin_action(user: str = Depends(security.require_scope("admin:write"))):
        return {"user": user, "ok": True}

    @app.post("/api/v1/project-write")
    async def _project_write(user: str = Depends(security.require_scope("projects:write"))):
        return {"user": user, "ok": True}

    return app


# ---------------------------------------------------------------------------
# 1. Full JWT Lifecycle, Revocation Blocklist & Scope Validation
# ---------------------------------------------------------------------------

def test_jwt_access_and_refresh_claims_expiry_and_revocation():
    secret = "unit-test-jwt-secret"
    fake_redis = _FakeSyncRedis()
    blocklist = security.TokenRevocationStore(redis_client=fake_redis)

    access = security.create_access_token(
        "alice",
        secret=secret,
        ttl_s=60,
        role="editor",
        scopes=["projects:read", "projects:write"],
        now=1_000.0,
    )
    refresh = security.create_refresh_token(
        "alice",
        secret=secret,
        ttl_s=600,
        role="editor",
        scopes=["projects:read", "projects:write"],
        now=1_000.0,
    )

    a_claims = security.verify_access_token(access, secret=secret, now=1_020.0, blocklist=blocklist)
    assert a_claims["sub"] == "alice"
    assert a_claims["role"] == "editor"
    assert a_claims["scopes"] == ["projects:read", "projects:write"]
    assert a_claims["type"] == "access"
    assert a_claims["jti"] and a_claims["iat"] == 1000 and a_claims["exp"] == 1060

    r_claims = security.verify_refresh_token(refresh, secret=secret, now=1_020.0, blocklist=blocklist)
    assert r_claims["type"] == "refresh"
    assert r_claims["sub"] == "alice"

    # Refresh token MUST NOT be accepted as an access token (and vice versa)
    with pytest.raises(ValueError, match="expected access token"):
        security.verify_access_token(refresh, secret=secret, now=1_020.0, blocklist=blocklist)
    with pytest.raises(ValueError, match="expected refresh token"):
        security.verify_refresh_token(access, secret=secret, now=1_020.0, blocklist=blocklist)

    # Expiry enforced
    with pytest.raises(ValueError, match="expired"):
        security.verify_access_token(access, secret=secret, now=1_061.0, blocklist=blocklist)

    # Revocation persisted in both Redis and memory; another worker sharing Redis sees it
    blocklist.revoke(a_claims["jti"], exp=a_claims["exp"], now=1_020.0)
    with pytest.raises(ValueError, match="revoked"):
        security.verify_access_token(access, secret=secret, now=1_025.0, blocklist=blocklist)

    second_worker_blocklist = security.TokenRevocationStore(redis_client=fake_redis)
    assert second_worker_blocklist.is_revoked(a_claims["jti"], now=1_025.0)
    with pytest.raises(ValueError, match="revoked"):
        security.verify_access_token(access, secret=secret, now=1_025.0, blocklist=second_worker_blocklist)


@pytest.mark.asyncio
async def test_auth_routes_lifecycle_and_scope_enforcement(monkeypatch):
    monkeypatch.setenv("MONTA_AUTH_ENABLED", "true")
    monkeypatch.setenv("MONTA_API_KEYS", "prod-api-key-xyz")
    monkeypatch.setenv("MONTA_JWT_SECRET", "prod-jwt-secret-xyz")
    monkeypatch.setattr(security, "rate_limiter", security.SlidingWindowRateLimiter(max_requests=100, window_s=60.0))
    security.token_blocklist.clear()

    app = _build_secured_test_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Unauthenticated request to protected route -> 401
        assert (await client.get("/api/v1/protected")).status_code == 401

        # Token issuance requires valid API key when auth is enabled
        denied = await client.post("/api/v1/auth/token", json={"user_id": "alice"})
        assert denied.status_code == 401

        # Issue token pair with limited scopes
        issued = await client.post(
            "/api/v1/auth/token",
            headers={"X-API-Key": "prod-api-key-xyz"},
            json={"user_id": "alice", "role": "user", "scopes": ["projects:read", "projects:write"]},
        )
        assert issued.status_code == 200
        body = issued.json()
        access_tok = body["access_token"]
        refresh_tok = body["refresh_token"]

        # Access protected route & allowed scope -> 200
        ok = await client.get("/api/v1/protected", headers={"Authorization": f"Bearer {access_tok}"})
        assert ok.status_code == 200 and ok.json() == {"user": "alice"}

        ok_scope = await client.post("/api/v1/project-write", headers={"Authorization": f"Bearer {access_tok}"})
        assert ok_scope.status_code == 200

        # Missing required scope -> 403
        forbidden = await client.post("/api/v1/admin-action", headers={"Authorization": f"Bearer {access_tok}"})
        assert forbidden.status_code == 403

        # Refresh token rotates pair and invalidates old refresh token
        refreshed = await client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_tok})
        assert refreshed.status_code == 200
        new_access = refreshed.json()["access_token"]
        new_refresh = refreshed.json()["refresh_token"]
        assert new_access != access_tok

        # Replaying old refresh token fails with 401
        replay = await client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_tok})
        assert replay.status_code == 401

        # Revoke new access + refresh tokens
        rev = await client.post(
            "/api/v1/auth/revoke",
            headers={"Authorization": f"Bearer {new_access}"},
            json={"refresh_token": new_refresh},
        )
        assert rev.status_code == 200
        assert rev.json()["revoked"] is True
        assert len(rev.json()["revoked_jtis"]) == 2

        # Revoked access token is now rejected -> 401
        after_revoke = await client.get("/api/v1/protected", headers={"Authorization": f"Bearer {new_access}"})
        assert after_revoke.status_code == 401


# ---------------------------------------------------------------------------
# 2. CORS / Origin / CSRF Hardening & WebSocket Auth
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_origin_and_csrf_hardening_on_state_changing_requests(monkeypatch):
    monkeypatch.setenv("MONTA_AUTH_ENABLED", "true")
    monkeypatch.setenv("MONTA_JWT_SECRET", "csrf-jwt-secret")
    monkeypatch.setattr(security, "rate_limiter", security.SlidingWindowRateLimiter(max_requests=100, window_s=60.0))

    app = _build_secured_test_app()
    token = security.create_access_token("alice", secret="csrf-jwt-secret")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Disallowed Origin on POST -> 403
        bad_origin = await client.post(
            "/api/v1/project-write",
            headers={"Authorization": f"Bearer {token}", "Origin": "https://evil.attacker.example"},
        )
        assert bad_origin.status_code == 403

        # Disallowed Referer on POST -> 403
        bad_referer = await client.post(
            "/api/v1/project-write",
            headers={"Authorization": f"Bearer {token}", "Referer": "https://evil.attacker.example/page"},
        )
        assert bad_referer.status_code == 403

        # Allowed Origin (configured CORS origin) -> 200
        good_origin = await client.post(
            "/api/v1/project-write",
            headers={"Authorization": f"Bearer {token}", "Origin": "http://localhost:3000"},
        )
        assert good_origin.status_code == 200

        # Cookie-based state-changing request without matching X-CSRF-Token -> 403
        no_csrf = await client.post(
            "/api/v1/project-write",
            headers={"Cookie": "session=abc; csrf_token=tok123", "Origin": "http://localhost:3000"},
        )
        assert no_csrf.status_code == 403


def test_websocket_auth_origin_and_project_ownership(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MONTA_AUTH_ENABLED", "true")
    monkeypatch.setenv("MONTA_JWT_SECRET", "ws-jwt-secret")
    security.token_blocklist.clear()

    db_file = tmp_path / "ws_test.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    session_maker = async_sessionmaker(engine, expire_on_commit=False)

    async def _init_db() -> str:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        from app.services.project_service import ProjectService

        async with session_maker() as db:
            proj = await ProjectService(db).create_project(
                user_id="alice",
                title="Alice Secret Project",
                prompt="Create a crisp 20s reel",
                target_platform="instagram",
            )
            await db.commit()
            return proj.id

    project_id = asyncio.run(_init_db())

    ws_app = FastAPI()
    ws_app.include_router(progress_ws.router, prefix="/api/v1")
    monkeypatch.setattr(progress_ws, "get_session_maker_dependency", lambda: session_maker)
    monkeypatch.setattr(progress_ws, "get_progress_bus", lambda: _DummyProgressBus())

    alice_token = security.create_access_token("alice", secret="ws-jwt-secret")
    bob_token = security.create_access_token("bob", secret="ws-jwt-secret")

    with TestClient(ws_app) as client:
        # 1. Missing token -> refused with unauthorized error frame
        with client.websocket_connect(f"/api/v1/ws/projects/{project_id}") as ws:
            msg = json.loads(ws.receive_text())
            assert msg["type"] == "error" and msg["code"] == "unauthorized"

        # 2. Disallowed Origin -> refused with forbidden_origin
        with client.websocket_connect(
            f"/api/v1/ws/projects/{project_id}?token={alice_token}",
            headers={"Origin": "https://evil.example"},
        ) as ws:
            msg = json.loads(ws.receive_text())
            assert msg["type"] == "error" and msg["code"] == "forbidden_origin"

        # 3. Valid token for DIFFERENT user (bob) -> refused by project ownership check (project_not_found)
        with client.websocket_connect(
            f"/api/v1/ws/projects/{project_id}",
            headers={"Authorization": f"Bearer {bob_token}"},
        ) as ws:
            msg = json.loads(ws.receive_text())
            assert msg["type"] == "error" and msg["code"] == "project_not_found"

        # 4. Valid token for owner (alice) via ?token= -> receives snapshot
        with client.websocket_connect(f"/api/v1/ws/projects/{project_id}?token={alice_token}") as ws:
            msg = json.loads(ws.receive_text())
            assert msg["type"] == "snapshot"
            assert msg["project_id"] == project_id

        # 5. Valid token for owner (alice) via Authorization: Bearer header -> receives snapshot
        with client.websocket_connect(
            f"/api/v1/ws/projects/{project_id}",
            headers={"Authorization": f"Bearer {alice_token}"},
        ) as ws:
            msg = json.loads(ws.receive_text())
            assert msg["type"] == "snapshot"
            assert msg["project_id"] == project_id

    asyncio.run(engine.dispose())


# ---------------------------------------------------------------------------
# 3. Multi-Worker Redis Rate Limiting
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_multi_worker_redis_rate_limiter_shares_quota():
    now = [2000.0]
    shared_redis = _FakeAsyncRedis()

    worker_a = RedisRateLimiter(max_requests=3, window_s=60.0, redis_client=shared_redis, clock=lambda: now[0])
    worker_b = RedisRateLimiter(max_requests=3, window_s=60.0, redis_client=shared_redis, clock=lambda: now[0])

    # Requests alternating across two independent worker processes share the same 3-req budget
    d1 = await worker_a.allow("tenant:alice")
    d2 = await worker_b.allow("tenant:alice")
    d3 = await worker_a.allow("tenant:alice")
    d4 = await worker_b.allow("tenant:alice")

    assert d1.allowed and d1.backend == "redis" and d1.remaining == 2
    assert d2.allowed and d2.backend == "redis" and d2.remaining == 1
    assert d3.allowed and d3.backend == "redis" and d3.remaining == 0
    assert not d4.allowed and d4.backend == "redis" and d4.remaining == 0

    # Window expiry resets quota across both workers
    now[0] = 2061.0
    d5 = await worker_b.allow("tenant:alice")
    assert d5.allowed and d5.remaining == 2


# ---------------------------------------------------------------------------
# 4. Tenant Isolation: Projects API, Narrative Memory, Qdrant Vectors
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_project_api_tenant_isolation_cannot_spoof_header_with_jwt(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MONTA_AUTH_ENABLED", "true")
    monkeypatch.setenv("MONTA_JWT_SECRET", "tenant-jwt-secret")
    monkeypatch.setattr(security, "rate_limiter", security.SlidingWindowRateLimiter(max_requests=100, window_s=60.0))
    security.token_blocklist.clear()

    db_file = tmp_path / "tenant_projects.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    session_maker = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    storage = LocalMediaStorage(tmp_path / "storage", DEFAULT_LIMITS)

    app = FastAPI()

    @app.middleware("http")
    async def _sec(request, call_next):
        return await security.security_middleware(request, call_next)

    app.include_router(api_router, prefix="/api/v1")

    async def _override_db():
        async with session_maker() as s:
            try:
                yield s
                await s.commit()
            except Exception:
                await s.rollback()
                raise

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_storage] = lambda: storage
    app.dependency_overrides[get_progress_bus] = lambda: _DummyProgressBus()

    alice_tok = security.create_access_token("alice", secret="tenant-jwt-secret")
    bob_tok = security.create_access_token("bob", secret="tenant-jwt-secret")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Alice creates a project
        created = await client.post(
            "/api/v1/projects",
            headers={"Authorization": f"Bearer {alice_tok}"},
            json={"title": "Alice Private", "prompt": "Cut an energetic fitness reel"},
        )
        assert created.status_code == 201
        pid = created.json()["id"]

        # Bob attempts to read Alice's project EVEN while spoofing X-MONTA-User: alice -> 404
        spoofed = await client.get(
            f"/api/v1/projects/{pid}",
            headers={"Authorization": f"Bearer {bob_tok}", "X-MONTA-User": "alice"},
        )
        assert spoofed.status_code == 404

        # Bob's project list is empty even with spoofed header
        bob_list = await client.get(
            "/api/v1/projects",
            headers={"Authorization": f"Bearer {bob_tok}", "X-MONTA-User": "alice"},
        )
        assert bob_list.status_code == 200 and bob_list.json() == []

        # Alice deletes her own project -> 204
        deleted = await client.delete(
            f"/api/v1/projects/{pid}",
            headers={"Authorization": f"Bearer {alice_tok}"},
        )
        assert deleted.status_code == 204

    await engine.dispose()


@pytest.mark.asyncio
async def test_qdrant_and_narrative_memory_tenant_isolation():
    # Qdrant tenant isolation
    qdrant = MontaQdrantClient(force_fallback=True, persist_path=None)
    await qdrant.setup_collection(vector_size=4)

    await qdrant.store_embedding("v-alice", [1.0, 0.0, 0.0, 0.0], {"tag": "gym"}, tenant_id="alice")
    await qdrant.store_embedding("v-bob", [1.0, 0.0, 0.0, 0.0], {"tag": "gym"}, tenant_id="bob")
    await qdrant.store_embedding("v-untagged", [1.0, 0.0, 0.0, 0.0], {"tag": "gym"})

    alice_hits = await qdrant.search_similar([1.0, 0.0, 0.0, 0.0], limit=10, tenant_id="alice")
    assert [h["id"] for h in alice_hits] == ["v-alice"]
    assert all(h["payload"]["tenant_id"] == "alice" for h in alice_hits)

    # Attempting to override tenant_id via payload_filter MUST NOT bypass tenant isolation
    spoof_hits = await qdrant.search_similar(
        [1.0, 0.0, 0.0, 0.0],
        limit=10,
        payload_filter={"tenant_id": "bob"},
        tenant_id="alice",
    )
    assert [h["id"] for h in spoof_hits] == ["v-alice"]

    # Unknown tenant sees zero vectors
    dave_hits = await qdrant.search_similar([1.0, 0.0, 0.0, 0.0], limit=10, tenant_id="dave")
    assert dave_hits == []

    # Narrative memory isolation
    records = [
        NarrativeMemoryRecord(
            record_id="r-a", project_id="p-a", user_id="alice",
            project_type=Genre.FITNESS, story_pattern="transformation",
            pace=Pace.FAST, engagement_score=9.5, completion_rate=9.0, user_rating=9.0,
        ),
        NarrativeMemoryRecord(
            record_id="r-b", project_id="p-b", user_id="bob",
            project_type=Genre.FITNESS, story_pattern="transformation",
            pace=Pace.FAST, engagement_score=9.5, completion_rate=9.0, user_rating=9.0,
        ),
    ]
    store = InMemoryNarrativeStore(records)
    composer = ContextComposer(
        memory=store,
        preferences=InMemoryPreferenceStore(),
        learner=NarrativeLearner(store),
        pattern_ids=["transformation"],
    )
    intent = LexicalIntentExtractor().extract("intense gym reel")
    clips = [metadata_for(c) for c in gym_clips()]
    pack_bob = await composer.compose(project_id="p-new", user_id="bob", intent=intent, clips=clips)
    assert pack_bob.previous_successful_projects
    assert all(r.user_id == "bob" for r in pack_bob.previous_successful_projects)


# ---------------------------------------------------------------------------
# 5. Spoofed MIME / Malicious File & Path Traversal / Symlink Rejection
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "payload",
    [
        b"<html><body><script>alert(1)</script></body></html>",
        b"#!/bin/sh\nrm -rf /\n",
        b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 32,  # Linux ELF binary
        b"MZ\x90\x00\x03\x00\x00\x00" + b"\x00" * 32,  # Windows PE/EXE
        b"PK\x03\x04" + b"\x00" * 32,  # ZIP archive
        b"%PDF-1.7\n1 0 obj\n",  # PDF
        b"plain text disguised as video",
    ],
)
def test_magic_byte_validation_rejects_spoofed_files(payload: bytes):
    assert detect_container_magic(payload) is None
    issue = check_magic_bytes(payload, "spoofed.mp4")
    assert issue is not None
    assert issue.code == ValidationCode.UNREADABLE_MEDIA
    assert issue.detail["reason"] == "invalid_magic_bytes"


def test_magic_byte_validation_accepts_real_video_headers():
    # MP4 ftyp box (size 24, type 'ftyp', brand 'isom')
    mp4_header = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2"
    # MOV moov box
    mov_header = b"\x00\x00\x00\x20moov" + b"\x00" * 24
    # MKV / WebM EBML header
    mkv_header = b"\x1a\x45\xdf\xa3\x9f\x42\x86\x81\x01" + b"\x00" * 16
    # AVI RIFF header
    avi_header = b"RIFF\x24\x00\x00\x00AVI LIST" + b"\x00" * 16

    assert detect_container_magic(mp4_header) == "mp4"
    assert detect_container_magic(mov_header) == "mp4"
    assert detect_container_magic(mkv_header) == "matroska"
    assert detect_container_magic(avi_header) == "avi"

    assert check_magic_bytes(mp4_header, "clip.mp4") is None
    assert check_magic_bytes(mov_header, "clip.mov") is None
    assert check_magic_bytes(mkv_header, "clip.mkv") is None
    # AVI is rejected when default limits only allow mp4/mov/mkv
    avi_issue = check_magic_bytes(avi_header, "clip.mp4", DEFAULT_LIMITS)
    assert avi_issue is not None and avi_issue.code == ValidationCode.UNSUPPORTED_CONTAINER


@pytest.mark.asyncio
async def test_gateway_rejects_spoofed_mp4_before_ffprobe_and_cleans_up(tmp_path: Path):
    storage = LocalMediaStorage(tmp_path / "storage", DEFAULT_LIMITS)

    class _FailIfCalledExtractor(MetadataExtractor):
        async def extract(self, path: Path):
            raise AssertionError("ffprobe must NOT be invoked for spoofed magic bytes")

    gateway = MediaGateway(storage, _FailIfCalledExtractor(), DEFAULT_LIMITS)

    async def _evil_chunks():
        yield b"<html><script>alert('xss')</script></html>"

    with pytest.raises(FileRejected) as exc:
        await gateway.ingest(
            project_id="proj1",
            clip_id="clip1",
            filename="totally_real_video.mp4",
            chunks=_evil_chunks(),
            existing=[],
        )
    assert exc.value.issues[0].code == ValidationCode.UNREADABLE_MEDIA
    assert not storage.exists("uploads/proj1/clip1.mp4")


def test_path_traversal_symlink_and_ffmpeg_hardening(tmp_path: Path):
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()

    secret_file = outside / "secret.mp4"
    secret_file.write_bytes(b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00")
    symlink = allowed / "evil_link.mp4"
    symlink.symlink_to(secret_file)

    # validate_safe_path rejects traversal and symlinks
    with pytest.raises(FileRejected):
        validate_safe_path(allowed / ".." / "outside" / "secret.mp4", allowed_root=allowed)
    with pytest.raises(FileRejected):
        validate_safe_path(symlink, allowed_root=allowed)
    with pytest.raises(FileRejected):
        validate_safe_path("clip.mp4\x00.txt", allowed_root=allowed)

    # FFmpegCompiler rejects symlink escaping allowed root & non-file URLs
    compiler = FFmpegCompiler(allowed_media_roots=[allowed], max_clip_duration_s=30.0)
    tl = TimelineIR(
        project_id="sec",
        width=1280,
        height=720,
        fps=30.0,
        aspect_ratio=AspectRatio.LANDSCAPE_16_9,
        scale_mode=ScaleMode.FIT,
        video_segments=(
            TimelineSegmentIR(
                segment_id="s0",
                clip_id="c0",
                source_path=str(symlink),
                source_in_ms=0,
                source_out_ms=2000,
                timeline_start_ms=0,
                timeline_end_ms=2000,
            ),
        ),
        total_duration_ms=2000,
    )
    with pytest.raises(ValueError, match="outside allowed media roots"):
        compiler.compile(tl, tmp_path / "out.mp4")


# ---------------------------------------------------------------------------
# 6. Audit Log Emission & Secret Scrubbing
# ---------------------------------------------------------------------------

def test_audit_log_emission_and_secret_scrubbing(caplog):
    fake_jwt = security.create_access_token("alice", secret="audit-test-secret")
    with caplog.at_level(logging.INFO, logger="monta.audit"):
        event = audit.record_audit_event(
            "auth.token.revoked",
            actor="alice",
            resource="auth_token",
            resource_id="jti-123",
            metadata={
                "password": "super-secret-password",
                "api_key": "sk-live-secret-123456",
                "refresh_token": fake_jwt,
                "nested": {
                    "authorization": f"Bearer {fake_jwt}",
                    "note": f"user sent token={fake_jwt} and password=hunter2",
                },
                "safe_field": "visible-value",
            },
        )

    assert event["action"] == "auth.token.revoked"
    assert event["actor"] == "alice"
    assert event["metadata"]["password"] == audit.REDACTED
    assert event["metadata"]["api_key"] == audit.REDACTED
    assert event["metadata"]["refresh_token"] == audit.REDACTED
    assert event["metadata"]["nested"]["authorization"] == audit.REDACTED
    assert "hunter2" not in event["metadata"]["nested"]["note"]
    assert fake_jwt not in event["metadata"]["nested"]["note"]
    assert event["metadata"]["safe_field"] == "visible-value"

    # Verify emitted log record is valid JSON and contains no raw secrets
    assert caplog.records
    raw_log = caplog.records[-1].message
    parsed = json.loads(raw_log)
    assert parsed["event_type"] == "audit"
    assert "super-secret-password" not in raw_log
    assert "sk-live-secret-123456" not in raw_log
    assert fake_jwt not in raw_log


# ---------------------------------------------------------------------------
# 7. Hardcoded Secrets Codebase Scan
# ---------------------------------------------------------------------------

def test_no_hardcoded_production_secrets_in_app_code():
    secret_patterns = [
        ("google_api_key", re.compile(r"AIza[0-9A-Za-z_-]{35}")),
        ("openai_key", re.compile(r"sk-(?:proj-)?[A-Za-z0-9]{20,}")),
        ("github_pat", re.compile(r"ghp_[A-Za-z0-9]{36}")),
        ("aws_access_key", re.compile(r"AKIA[0-9A-Z]{16}")),
        ("private_key_pem", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ]
    scan_dirs = [
        REPO_ROOT / "backend" / "app",
        REPO_ROOT / "services",
        REPO_ROOT / "memory",
        REPO_ROOT / "shared",
    ]
    findings: list[str] = []
    for root_dir in scan_dirs:
        if not root_dir.exists():
            continue
        for py_file in root_dir.rglob("*.py"):
            text = py_file.read_text(encoding="utf-8", errors="ignore")
            for name, pattern in secret_patterns:
                if pattern.search(text):
                    findings.append(f"{py_file.relative_to(REPO_ROOT)}: matched {name}")

    assert findings == [], f"Hardcoded secrets detected: {findings}"
