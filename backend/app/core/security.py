"""
MONTA Backend — API Security, Auth, CSRF & Per-User Rate Limiting
===================================================================
Provides:
* API Key authentication (``X-API-Key`` header validated with constant-time comparison).
* Full HMAC-SHA256 JWT lifecycle: Access JWT (``exp``, ``iat``, ``jti``, ``sub``, ``role``,
  ``scopes``) and Refresh JWT (``type: "refresh"``).
* Token revocation blocklist (Redis when available + thread-safe in-memory fallback).
* Permission/scope validation dependency (``require_scope(...)``).
* Origin / CSRF validation for state-changing HTTP requests when auth is enabled.
* Per-user sliding-window rate limiter with ``Retry-After`` and ``X-RateLimit-*`` headers.
* Opt-in enforcement controlled by ``MONTA_AUTH_ENABLED=true`` (default ``false`` in
  development so existing local and test workflows continue working seamlessly).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Sequence
from urllib.parse import urlparse

from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse

from app.config import settings

logger = logging.getLogger("monta.security")

PUBLIC_PATHS: frozenset[str] = frozenset({
    "/",
    "/docs",
    "/docs/oauth2-redirect",
    "/redoc",
    "/openapi.json",
    "/api/v1/health",
    "/api/v1/health/",
    "/api/v1/metrics",
    "/api/v1/metrics/",
    "/api/v1/auth/token",
    "/api/v1/auth/refresh",
})

STATE_CHANGING_METHODS: frozenset[str] = frozenset({"POST", "PUT", "PATCH", "DELETE"})

DEFAULT_USER_SCOPES: tuple[str, ...] = (
    "projects:read",
    "projects:write",
    "render:write",
)

_TRUTHY = frozenset({"1", "true", "yes", "on"})


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    padding = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + padding)


def is_auth_enabled() -> bool:
    """Return True when API authentication is explicitly enabled via ``MONTA_AUTH_ENABLED``."""
    return os.getenv("MONTA_AUTH_ENABLED", "false").strip().lower() in _TRUTHY


def is_rate_limit_enabled() -> bool:
    """Rate limiting is active whenever auth is enabled or ``MONTA_RATE_LIMIT_ENABLED=true``."""
    raw = os.getenv("MONTA_RATE_LIMIT_ENABLED", "").strip().lower()
    if raw:
        return raw in _TRUTHY
    return is_auth_enabled()


def get_jwt_secret() -> str:
    return os.getenv("MONTA_JWT_SECRET") or settings.SECRET_KEY


def get_configured_api_keys() -> tuple[str, ...]:
    raw = os.getenv("MONTA_API_KEYS", "")
    return tuple(k.strip() for k in raw.split(",") if k.strip())


def get_allowed_origins() -> frozenset[str]:
    """Return the set of normalized allowed origins for CORS/CSRF checks."""
    origins = {o.rstrip("/").lower() for o in settings.CORS_ORIGINS if o}
    extra = os.getenv("MONTA_ALLOWED_ORIGINS", "")
    for item in extra.split(","):
        cleaned = item.strip().rstrip("/").lower()
        if cleaned:
            origins.add(cleaned)
    return frozenset(origins)


def _normalize_origin(raw: str) -> str:
    parsed = urlparse(raw.strip())
    if not parsed.scheme or not parsed.netloc:
        return ""
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


# ---------------------------------------------------------------------------
# Token Revocation Blocklist (Redis + in-memory fallback)
# ---------------------------------------------------------------------------

class TokenRevocationStore:
    """Tracks revoked JWT ``jti`` values in Redis when available, with in-memory fallback."""

    def __init__(
        self,
        *,
        redis_client: Any | None = None,
        redis_url: str | None = None,
        key_prefix: str = "monta:revoked_jti:",
    ):
        self._client = redis_client
        self._redis_url = redis_url
        self._key_prefix = key_prefix
        self._client_init_attempted = redis_client is not None
        self._revoked: dict[str, float] = {}
        self._lock = threading.Lock()

    def _get_redis(self) -> Any | None:
        if self._client is not None:
            return self._client
        if self._client_init_attempted or not self._redis_url:
            return None
        self._client_init_attempted = True
        try:
            import redis  # type: ignore

            client = redis.Redis.from_url(
                self._redis_url,
                decode_responses=True,
                socket_connect_timeout=0.5,
                socket_timeout=0.5,
            )
            client.ping()
            self._client = client
        except Exception as exc:
            logger.debug("Redis revocation store unavailable (%s); using in-memory fallback", exc)
            self._client = None
        return self._client

    def _redis_key(self, jti: str) -> str:
        return f"{self._key_prefix}{jti}"

    def _prune_memory(self, now: float) -> None:
        expired = [k for k, exp in self._revoked.items() if exp <= now]
        for k in expired:
            self._revoked.pop(k, None)

    def revoke(self, jti: str, *, exp: float | None = None, now: float | None = None) -> None:
        """Mark ``jti`` as revoked until ``exp`` (defaults to 7 days from now)."""
        if not jti:
            return
        current = time.time() if now is None else now
        expiry = float(exp) if exp is not None else (current + 86400 * 7)
        ttl_s = max(1, int(expiry - current))
        with self._lock:
            self._prune_memory(current)
            self._revoked[jti] = expiry

        client = self._get_redis()
        if client is not None:
            try:
                client.set(self._redis_key(jti), "1", ex=ttl_s)
            except Exception as exc:
                logger.warning("Redis token revocation write failed (%s); kept in-memory", exc)

    def is_revoked(self, jti: str, *, now: float | None = None) -> bool:
        """Return True if ``jti`` has been revoked and has not yet expired."""
        if not jti:
            return False
        current = time.time() if now is None else now
        with self._lock:
            self._prune_memory(current)
            exp = self._revoked.get(jti)
            if exp is not None and exp > current:
                return True

        client = self._get_redis()
        if client is not None:
            try:
                val = client.get(self._redis_key(jti))
                if val is not None:
                    return True
            except Exception as exc:
                logger.warning("Redis token revocation read failed (%s); relying on in-memory", exc)
        return False

    def clear(self) -> None:
        """Clear in-memory revocations (primarily for tests)."""
        with self._lock:
            self._revoked.clear()


token_blocklist = TokenRevocationStore(redis_url=os.getenv("MONTA_REVOCATION_REDIS_URL"))


# ---------------------------------------------------------------------------
# JWT Creation & Verification
# ---------------------------------------------------------------------------

def _sign_jwt(payload: dict[str, Any], secret: str | None = None) -> str:
    signing_key = (secret or get_jwt_secret()).encode("utf-8")
    header = {"alg": "HS256", "typ": "JWT"}
    header_b64 = _b64url_encode(json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    sig = hmac.new(signing_key, signing_input, hashlib.sha256).digest()
    return f"{header_b64}.{payload_b64}.{_b64url_encode(sig)}"


def create_access_token(
    user_id: str,
    *,
    secret: str | None = None,
    ttl_s: int = 3600,
    role: str = "user",
    scopes: Sequence[str] | None = None,
    jti: str | None = None,
    extra_claims: dict[str, Any] | None = None,
    now: float | None = None,
) -> str:
    """Create an HS256-signed Bearer Access JWT for ``user_id``."""
    issued_at = int(time.time() if now is None else now)
    payload: dict[str, Any] = {
        "sub": user_id,
        "iat": issued_at,
        "exp": issued_at + ttl_s,
        "jti": jti or uuid.uuid4().hex,
        "type": "access",
        "role": role,
        "scopes": list(scopes) if scopes is not None else list(DEFAULT_USER_SCOPES),
    }
    if extra_claims:
        payload.update(extra_claims)
    return _sign_jwt(payload, secret=secret)


def create_refresh_token(
    user_id: str,
    *,
    secret: str | None = None,
    ttl_s: int = 86400 * 7,
    role: str = "user",
    scopes: Sequence[str] | None = None,
    jti: str | None = None,
    extra_claims: dict[str, Any] | None = None,
    now: float | None = None,
) -> str:
    """Create an HS256-signed Refresh JWT (``type: "refresh"``) for ``user_id``."""
    issued_at = int(time.time() if now is None else now)
    payload: dict[str, Any] = {
        "sub": user_id,
        "iat": issued_at,
        "exp": issued_at + ttl_s,
        "jti": jti or uuid.uuid4().hex,
        "type": "refresh",
        "role": role,
        "scopes": list(scopes) if scopes is not None else list(DEFAULT_USER_SCOPES),
    }
    if extra_claims:
        payload.update(extra_claims)
    return _sign_jwt(payload, secret=secret)


def verify_token(
    token: str,
    *,
    secret: str | None = None,
    now: float | None = None,
    expected_type: str | None = None,
    check_revoked: bool = True,
    blocklist: TokenRevocationStore | None = None,
) -> dict[str, Any]:
    """Verify an HS256 JWT and return its decoded claims. Raises ``ValueError`` on failure."""
    parts = token.split(".")
    if len(parts) != 3:
        raise ValueError("malformed bearer token")
    header_b64, payload_b64, sig_b64 = parts
    try:
        header = json.loads(_b64url_decode(header_b64))
        payload = json.loads(_b64url_decode(payload_b64))
        provided_sig = _b64url_decode(sig_b64)
    except Exception as exc:
        raise ValueError("invalid token encoding") from exc

    if header.get("alg") != "HS256":
        raise ValueError("unsupported token algorithm")

    signing_key = (secret or get_jwt_secret()).encode("utf-8")
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    expected_sig = hmac.new(signing_key, signing_input, hashlib.sha256).digest()
    if not hmac.compare_digest(provided_sig, expected_sig):
        raise ValueError("invalid token signature")

    current_time = time.time() if now is None else now
    exp = payload.get("exp")
    if exp is not None:
        if not isinstance(exp, (int, float)) or current_time >= float(exp):
            raise ValueError("token expired")

    sub = payload.get("sub")
    if not isinstance(sub, str) or not sub.strip():
        raise ValueError("token missing subject")

    token_type = payload.get("type")
    if expected_type == "access":
        if token_type is not None and token_type != "access":
            raise ValueError("invalid token type: expected access token")
    elif expected_type == "refresh":
        if token_type != "refresh":
            raise ValueError("invalid token type: expected refresh token")

    if check_revoked:
        jti = payload.get("jti")
        store = blocklist if blocklist is not None else token_blocklist
        if isinstance(jti, str) and jti and store.is_revoked(jti, now=current_time):
            raise ValueError("token has been revoked")

    return payload


def verify_access_token(
    token: str,
    *,
    secret: str | None = None,
    now: float | None = None,
    check_revoked: bool = True,
    blocklist: TokenRevocationStore | None = None,
) -> dict[str, Any]:
    """Verify an HS256 Bearer Access JWT and return its decoded claims."""
    return verify_token(
        token,
        secret=secret,
        now=now,
        expected_type="access",
        check_revoked=check_revoked,
        blocklist=blocklist,
    )


def verify_refresh_token(
    token: str,
    *,
    secret: str | None = None,
    now: float | None = None,
    check_revoked: bool = True,
    blocklist: TokenRevocationStore | None = None,
) -> dict[str, Any]:
    """Verify an HS256 Refresh JWT (``type == "refresh"``) and return its decoded claims."""
    return verify_token(
        token,
        secret=secret,
        now=now,
        expected_type="refresh",
        check_revoked=check_revoked,
        blocklist=blocklist,
    )


def verify_api_key(api_key: str, allowed_keys: Iterable[str] | None = None) -> bool:
    """Constant-time check of ``api_key`` against configured keys."""
    if not api_key:
        return False
    keys = tuple(allowed_keys) if allowed_keys is not None else get_configured_api_keys()
    matched = False
    for candidate in keys:
        if hmac.compare_digest(api_key, candidate):
            matched = True
    return matched


# ---------------------------------------------------------------------------
# Scopes / Permissions
# ---------------------------------------------------------------------------

def has_scope(claims: dict[str, Any] | None, required_scope: str) -> bool:
    """Return True if ``claims`` grants ``required_scope``."""
    if not claims:
        return False
    if claims.get("role") == "admin":
        return True
    scopes = claims.get("scopes") or []
    if isinstance(scopes, str):
        scopes = scopes.split()
    if "*" in scopes or "admin" in scopes or required_scope in scopes:
        return True
    if ":" in required_scope:
        prefix = required_scope.split(":", 1)[0]
        if f"{prefix}:*" in scopes:
            return True
    return False


def require_scope(scope: str):
    """FastAPI dependency enforcing that the authenticated caller holds ``scope``."""

    async def _dependency(request: Request) -> str:
        if not is_auth_enabled():
            existing = getattr(request.state, "user_id", None)
            if isinstance(existing, str) and existing:
                return existing
            return request.headers.get("x-monta-user") or settings.DEFAULT_USER_ID

        claims = getattr(request.state, "auth_claims", None)
        if claims is None:
            user_id, claims = authenticate_request_with_claims(request)
            request.state.user_id = user_id
            request.state.auth_claims = claims

        if not has_scope(claims, scope):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Insufficient permissions: missing required scope '{scope}'",
            )
        return str(claims["sub"])

    return _dependency


# ---------------------------------------------------------------------------
# Origin / CSRF Validation
# ---------------------------------------------------------------------------

def is_origin_allowed(origin: str, *, request_origin: str | None = None) -> bool:
    """Return True if ``origin`` is in configured allowed origins or matches ``request_origin``."""
    normalized = _normalize_origin(origin)
    if not normalized:
        return False
    if request_origin and normalized == _normalize_origin(request_origin):
        return True
    return normalized in get_allowed_origins()


def validate_origin_csrf(request: Request) -> None:
    """Validate Origin/Referer and double-submit CSRF token on state-changing requests.

    Enforced only when ``MONTA_AUTH_ENABLED=true``.
    """
    if not is_auth_enabled():
        return
    if request.method.upper() not in STATE_CHANGING_METHODS:
        return

    req_origin = f"{request.url.scheme}://{request.url.netloc}" if request.url.netloc else None
    origin = request.headers.get("origin")
    if origin is not None:
        if not is_origin_allowed(origin, request_origin=req_origin):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Origin not allowed: {origin}",
            )
    else:
        referer = request.headers.get("referer")
        if referer is not None:
            if not is_origin_allowed(referer, request_origin=req_origin):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Referer origin not allowed",
                )

    # If a request authenticates via cookies without an explicit Authorization/X-API-Key
    # header, require a matching X-CSRF-Token header (double-submit cookie pattern).
    has_cookie = bool(request.headers.get("cookie"))
    has_explicit_auth = bool(
        request.headers.get("authorization") or request.headers.get("x-api-key")
    )
    if has_cookie and not has_explicit_auth:
        csrf_cookie = request.cookies.get("csrf_token", "")
        csrf_header = request.headers.get("x-csrf-token", "")
        if not csrf_cookie or not csrf_header or not hmac.compare_digest(csrf_cookie, csrf_header):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Missing or invalid CSRF token",
            )


# ---------------------------------------------------------------------------
# Rate Limiter
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    limit: int
    remaining: int
    retry_after_s: float


class SlidingWindowRateLimiter:
    """Thread-safe per-user sliding-window rate limiter."""

    def __init__(
        self,
        max_requests: int = 120,
        window_s: float = 60.0,
        *,
        clock: Callable[[], float] = time.monotonic,
    ):
        if max_requests <= 0:
            raise ValueError("max_requests must be positive")
        if window_s <= 0:
            raise ValueError("window_s must be positive")
        self.max_requests = max_requests
        self.window_s = window_s
        self._clock = clock
        self._buckets: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> RateLimitResult:
        now = self._clock()
        cutoff = now - self.window_s
        with self._lock:
            bucket = self._buckets.setdefault(key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.max_requests:
                retry_after = max(0.0, (bucket[0] + self.window_s) - now)
                return RateLimitResult(
                    allowed=False,
                    limit=self.max_requests,
                    remaining=0,
                    retry_after_s=round(retry_after, 3),
                )
            bucket.append(now)
            remaining = max(0, self.max_requests - len(bucket))
            return RateLimitResult(
                allowed=True,
                limit=self.max_requests,
                remaining=remaining,
                retry_after_s=0.0,
            )

    def reset(self, key: str | None = None) -> None:
        with self._lock:
            if key is None:
                self._buckets.clear()
            else:
                self._buckets.pop(key, None)


def _default_rate_limiter() -> SlidingWindowRateLimiter:
    max_req = int(os.getenv("MONTA_RATE_LIMIT_REQUESTS", "120"))
    window_s = float(os.getenv("MONTA_RATE_LIMIT_WINDOW_S", "60"))
    return SlidingWindowRateLimiter(max_requests=max_req, window_s=window_s)


rate_limiter = _default_rate_limiter()


# ---------------------------------------------------------------------------
# Request Authentication & Middleware
# ---------------------------------------------------------------------------

def authenticate_request_with_claims(request: Request) -> tuple[str, dict[str, Any]]:
    """Extract and validate caller identity + claims from Bearer JWT or X-API-Key."""
    if not is_auth_enabled():
        uid = request.headers.get("x-monta-user") or settings.DEFAULT_USER_ID
        return uid, {"sub": uid, "role": "user", "scopes": ["*"]}

    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        try:
            claims = verify_access_token(token)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=f"Invalid bearer token: {exc}",
                headers={"WWW-Authenticate": "Bearer"},
            ) from exc
        return str(claims["sub"]), claims

    api_key = request.headers.get("x-api-key", "").strip()
    if api_key:
        if not verify_api_key(api_key):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid API key",
            )
        uid = request.headers.get("x-monta-user") or "api-key-user"
        return uid, {"sub": uid, "role": "service", "scopes": ["*"]}

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required (provide Authorization: Bearer <jwt> or X-API-Key)",
        headers={"WWW-Authenticate": "Bearer"},
    )


def authenticate_request(request: Request) -> str:
    """Extract and validate caller identity from Bearer JWT or X-API-Key.

    Raises ``HTTPException(401)`` when authentication is enabled and credentials are
    missing or invalid. When authentication is disabled, returns the ``X-MONTA-User``
    header or ``settings.DEFAULT_USER_ID``.
    """
    user_id, _claims = authenticate_request_with_claims(request)
    return user_id


async def get_current_user(request: Request) -> str:
    """FastAPI dependency returning the authenticated (or local default) user id."""
    existing = getattr(request.state, "user_id", None)
    if isinstance(existing, str) and existing:
        return existing
    user_id, claims = authenticate_request_with_claims(request)
    request.state.user_id = user_id
    request.state.auth_claims = claims
    return user_id


def require_authenticated_user(user_id: str = Depends(get_current_user)) -> str:
    """Alias dependency for routes that explicitly declare an auth requirement."""
    return user_id


async def security_middleware(request: Request, call_next):
    """Enforce opt-in API auth, Origin/CSRF checks, and per-user sliding-window rate limiting."""
    path = request.url.path
    if request.method == "OPTIONS":
        return await call_next(request)

    try:
        validate_origin_csrf(request)
    except HTTPException as exc:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail},
            headers=exc.headers or {},
        )

    if path in PUBLIC_PATHS:
        return await call_next(request)

    try:
        user_id, claims = authenticate_request_with_claims(request)
    except HTTPException as exc:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail},
            headers=exc.headers or {},
        )

    request.state.user_id = user_id
    request.state.auth_claims = claims

    rl_result: RateLimitResult | None = None
    if is_rate_limit_enabled():
        client_host = request.client.host if request.client else "unknown"
        rl_key = f"user:{user_id}" if user_id else f"ip:{client_host}"
        rl_result = rate_limiter.allow(rl_key)
        if not rl_result.allowed:
            return JSONResponse(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                content={"detail": "Rate limit exceeded"},
                headers={
                    "Retry-After": str(max(1, int(rl_result.retry_after_s + 0.999))),
                    "X-RateLimit-Limit": str(rl_result.limit),
                    "X-RateLimit-Remaining": "0",
                },
            )

    response = await call_next(request)
    if rl_result is not None:
        response.headers["X-RateLimit-Limit"] = str(rl_result.limit)
        response.headers["X-RateLimit-Remaining"] = str(rl_result.remaining)
    return response
