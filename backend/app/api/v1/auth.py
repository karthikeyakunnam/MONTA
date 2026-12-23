"""
MONTA API v1 — Authentication & Token Lifecycle Endpoints
==========================================================
    POST /api/v1/auth/token    issue Access + Refresh JWT pair
    POST /api/v1/auth/refresh  rotate Refresh JWT for a fresh token pair
    POST /api/v1/auth/revoke   revoke Access and/or Refresh JWTs via blocklist
"""

from __future__ import annotations

from fastapi import APIRouter, Header, HTTPException, Request, status
from pydantic import BaseModel, Field

from app.core.audit import record_audit_event
from app.core.security import (
    DEFAULT_USER_SCOPES,
    create_access_token,
    create_refresh_token,
    is_auth_enabled,
    token_blocklist,
    verify_api_key,
    verify_refresh_token,
    verify_token,
)
from services.media_gateway.validation import validate_identifier

router = APIRouter()

ACCESS_TOKEN_TTL_S = 3600
REFRESH_TOKEN_TTL_S = 86400 * 7


class TokenRequest(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=64)
    role: str = Field(default="user", min_length=1, max_length=32)
    scopes: list[str] | None = None
    api_key: str | None = None


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int = ACCESS_TOKEN_TTL_S
    role: str
    scopes: list[str]


class RefreshRequest(BaseModel):
    refresh_token: str = Field(..., min_length=10)


class RevokeRequest(BaseModel):
    token: str | None = None
    refresh_token: str | None = None


class RevokeResponse(BaseModel):
    revoked: bool
    revoked_jtis: list[str]


def _client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


@router.post("/token", response_model=TokenResponse)
async def issue_token(
    body: TokenRequest,
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> TokenResponse:
    """Issue a signed Access JWT and Refresh JWT pair."""
    try:
        user_id = validate_identifier(body.user_id.strip(), "user_id")
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

    if is_auth_enabled():
        supplied_key = (x_api_key or body.api_key or "").strip()
        if not verify_api_key(supplied_key):
            record_audit_event(
                "auth.token.denied",
                actor=user_id,
                resource="auth_token",
                outcome="denied",
                ip_address=_client_ip(request),
                metadata={"reason": "invalid_api_key", "api_key": supplied_key},
            )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Valid API key required to issue tokens",
            )

    scopes = list(body.scopes) if body.scopes is not None else list(DEFAULT_USER_SCOPES)
    access_token = create_access_token(
        user_id,
        ttl_s=ACCESS_TOKEN_TTL_S,
        role=body.role,
        scopes=scopes,
    )
    refresh_token = create_refresh_token(
        user_id,
        ttl_s=REFRESH_TOKEN_TTL_S,
        role=body.role,
        scopes=scopes,
    )
    record_audit_event(
        "auth.token.issued",
        actor=user_id,
        resource="auth_token",
        outcome="success",
        ip_address=_client_ip(request),
        metadata={"role": body.role, "scopes": scopes},
    )
    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=ACCESS_TOKEN_TTL_S,
        role=body.role,
        scopes=scopes,
    )


@router.post("/refresh", response_model=TokenResponse)
async def refresh_access_token(body: RefreshRequest, request: Request) -> TokenResponse:
    """Exchange a valid Refresh JWT for a new Access + Refresh token pair."""
    try:
        claims = verify_refresh_token(body.refresh_token)
    except ValueError as exc:
        record_audit_event(
            "auth.refresh.denied",
            actor="unknown",
            resource="auth_token",
            outcome="denied",
            ip_address=_client_ip(request),
            metadata={"reason": str(exc), "refresh_token": body.refresh_token},
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid refresh token: {exc}",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    # Rotate: revoke the used refresh token so it cannot be replayed
    old_jti = claims.get("jti")
    if isinstance(old_jti, str) and old_jti:
        token_blocklist.revoke(old_jti, exp=claims.get("exp"))

    user_id = str(claims["sub"])
    role = str(claims.get("role") or "user")
    scopes = list(claims.get("scopes") or DEFAULT_USER_SCOPES)

    new_access = create_access_token(user_id, ttl_s=ACCESS_TOKEN_TTL_S, role=role, scopes=scopes)
    new_refresh = create_refresh_token(user_id, ttl_s=REFRESH_TOKEN_TTL_S, role=role, scopes=scopes)

    record_audit_event(
        "auth.token.refreshed",
        actor=user_id,
        resource="auth_token",
        resource_id=old_jti,
        outcome="success",
        ip_address=_client_ip(request),
        metadata={"role": role, "scopes": scopes},
    )
    return TokenResponse(
        access_token=new_access,
        refresh_token=new_refresh,
        expires_in=ACCESS_TOKEN_TTL_S,
        role=role,
        scopes=scopes,
    )


@router.post("/revoke", response_model=RevokeResponse)
async def revoke_tokens(
    request: Request,
    body: RevokeRequest | None = None,
) -> RevokeResponse:
    """Revoke one or more JWTs (from Authorization header and/or request body)."""
    candidates: list[str] = []
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        candidates.append(auth_header[7:].strip())
    if body is not None:
        if body.token:
            candidates.append(body.token.strip())
        if body.refresh_token:
            candidates.append(body.refresh_token.strip())

    if not candidates:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Provide a Bearer token header or token/refresh_token in the request body",
        )

    revoked_jtis: list[str] = []
    actor = getattr(request.state, "user_id", None) or "unknown"
    for raw in candidates:
        try:
            claims = verify_token(raw, check_revoked=False)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Cannot revoke invalid token: {exc}",
            ) from exc
        jti = claims.get("jti")
        if isinstance(jti, str) and jti:
            token_blocklist.revoke(jti, exp=claims.get("exp"))
            if jti not in revoked_jtis:
                revoked_jtis.append(jti)
        if actor == "unknown" and claims.get("sub"):
            actor = str(claims["sub"])

    record_audit_event(
        "auth.token.revoked",
        actor=actor,
        resource="auth_token",
        outcome="success",
        ip_address=_client_ip(request),
        metadata={"revoked_count": len(revoked_jtis), "revoked_jtis": revoked_jtis},
    )
    return RevokeResponse(revoked=True, revoked_jtis=revoked_jtis)
