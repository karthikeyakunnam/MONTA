"""
MONTA — Shared Redis Intelligence Cache (Layer 6)
==================================================
Implements the ``IntelligenceCache`` protocol over Redis with JSON serialization
and configurable TTL so multiple worker replicas share clip intelligence results.
"""

from __future__ import annotations

import hashlib
import logging
from typing import Any

from shared.contracts.clip import ClipIntelligence

logger = logging.getLogger("monta.intelligence.redis_cache")


class RedisIntelligenceCache:
    """Distributed ``IntelligenceCache`` backed by ``redis.asyncio`` with JSON + TTL."""

    def __init__(
        self,
        *,
        redis_client: Any | None = None,
        redis_url: str | None = None,
        key_prefix: str = "monta:intel:",
        ttl_s: int = 86_400,
    ):
        if redis_client is None and not redis_url:
            raise ValueError("Provide either redis_client or redis_url")
        if ttl_s <= 0:
            raise ValueError("ttl_s must be positive")
        self._client = redis_client
        self._redis_url = redis_url
        self._owns_client = redis_client is None
        self.key_prefix = key_prefix
        self.ttl_s = ttl_s

    def _get_client(self) -> Any:
        if self._client is None:
            import redis.asyncio as aioredis

            self._client = aioredis.from_url(self._redis_url, decode_responses=True)
        return self._client

    def _redis_key(self, key: str) -> str:
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        return f"{self.key_prefix}{digest}"

    async def get(self, key: str) -> ClipIntelligence | None:
        rkey = self._redis_key(key)
        try:
            raw = await self._get_client().get(rkey)
        except Exception as exc:
            logger.warning("redis intelligence cache get failed for %s: %s", rkey, exc)
            return None
        if raw is None:
            return None
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="replace")
        try:
            return ClipIntelligence.model_validate_json(raw)
        except ValueError as exc:
            logger.warning("ignoring invalid redis intelligence cache entry %s: %s", rkey, exc)
            return None

    async def put(self, key: str, value: ClipIntelligence) -> None:
        rkey = self._redis_key(key)
        payload = value.model_dump_json()
        try:
            await self._get_client().set(rkey, payload, ex=self.ttl_s)
        except Exception as exc:
            logger.warning("redis intelligence cache put failed for %s: %s", rkey, exc)

    async def delete(self, key: str) -> None:
        rkey = self._redis_key(key)
        try:
            await self._get_client().delete(rkey)
        except Exception as exc:
            logger.warning("redis intelligence cache delete failed for %s: %s", rkey, exc)

    async def aclose(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None
