"""
MONTA Backend — Structured JSON Audit Logging
==============================================
Emits structured JSON audit records for security-sensitive operations
(authentication, token revocation, project deletion, render promotion,
GDPR export/reset) while scrubbing secrets, tokens, and credentials.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger("monta.audit")

REDACTED = "[REDACTED]"

_SENSITIVE_KEY_TOKENS: tuple[str, ...] = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "cookie",
    "credential",
    "private_key",
    "jwt",
    "bearer",
    "x-api-key",
    "x_api_key",
)

_JWT_PATTERN = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
_BEARER_PATTERN = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}")
_INLINE_SECRET_PATTERN = re.compile(
    r"(?i)\b(password|passwd|secret|token|api_key|apikey|access_token|refresh_token)\s*[:=]\s*([^\s,;\"']+)"
)


def _is_sensitive_key(key: str) -> bool:
    lowered = key.strip().lower()
    return any(tok in lowered for tok in _SENSITIVE_KEY_TOKENS)


def _scrub_string(text: str) -> str:
    cleaned = _BEARER_PATTERN.sub(f"Bearer {REDACTED}", text)
    cleaned = _JWT_PATTERN.sub(REDACTED, cleaned)
    cleaned = _INLINE_SECRET_PATTERN.sub(lambda m: f"{m.group(1)}={REDACTED}", cleaned)
    return cleaned


def scrub_sensitive_data(value: Any) -> Any:
    """Recursively redact secrets, tokens, passwords, and API keys."""
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if _is_sensitive_key(key_str):
                result[key_str] = REDACTED
            else:
                result[key_str] = scrub_sensitive_data(v)
        return result
    if isinstance(value, list):
        return [scrub_sensitive_data(item) for item in value]
    if isinstance(value, tuple):
        return [scrub_sensitive_data(item) for item in value]
    if isinstance(value, str):
        return _scrub_string(value)
    return value


def record_audit_event(
    action: str,
    *,
    actor: str,
    resource: str | None = None,
    resource_id: str | None = None,
    outcome: str = "success",
    metadata: dict[str, Any] | None = None,
    ip_address: str | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    """Emit a structured JSON audit log entry with all sensitive fields scrubbed."""
    event: dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "event_type": "audit",
        "action": action,
        "actor": actor,
        "resource": resource,
        "resource_id": resource_id,
        "outcome": outcome,
        "ip_address": ip_address,
        "request_id": request_id,
        "metadata": scrub_sensitive_data(metadata) if metadata else {},
    }
    serialized = json.dumps(event, sort_keys=True, default=str)
    logger.info(serialized, extra={"audit_event": event})
    return event
