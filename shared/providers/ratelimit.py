"""
MONTA — Distributed Provider Rate Limiter
===========================================
Sliding-window rate limiter over Redis (atomic Lua script) with automatic local
``asyncio`` fallback when Redis is unavailable or unconfigured.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable

logger = logging.getLogger("monta.providers.ratelimit")

# Atomic sliding-window Lua script:
# KEYS[1] = sorted set key
# ARGV[1] = now_ms
# ARGV[2] = window_ms
# ARGV[3] = max_requests
# ARGV[4] = cost
# ARGV[5] = unique member prefix
# Returns: {allowed (0/1), remaining, retry_after_ms}
_SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local max_req = tonumber(ARGV[3])
local cost = tonumber(ARGV[4])
local member_prefix = ARGV[5]
local cutoff = now_ms - window_ms

redis.call('ZREMRANGEBYSCORE', key, '-inf', cutoff)
local current = redis.call('ZCARD', key)

if current + cost > max_req then
    local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
    local retry_ms = window_ms
    if oldest and #oldest >= 2 then
        retry_ms = math.max(0, tonumber(oldest[2]) + window_ms - now_ms)
    end
    return {0, math.max(0, max_req - current), retry_ms}
end

for i = 1, cost do
    redis.call('ZADD', key, now_ms, member_prefix .. ':' .. tostring(i))
end
redis.call('PEXPIRE', key, window_ms + 1000)
local remaining = math.max(0, max_req - (current + cost))
return {1, remaining, 0}
"""


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    remaining: int
    retry_after_s: float
    backend: str  # "redis" or "local"


class RedisRateLimiter:
    """Distributed sliding-window rate limiter over Redis with local ``asyncio`` fallback."""

    def __init__(
        self,
        *,
        max_requests: int = 60,
        window_s: float = 60.0,
        redis_client: Any | None = None,
        redis_url: str | None = None,
        key_prefix: str = "monta:ratelimit:",
        clock: Callable[[], float] = time.time,
    ):
        if max_requests <= 0:
            raise ValueError("max_requests must be positive")
        if window_s <= 0:
            raise ValueError("window_s must be positive")
        self.max_requests = max_requests
        self.window_s = window_s
        self.key_prefix = key_prefix
        self._client = redis_client
        self._redis_url = redis_url
        self._owns_client = redis_client is None and bool(redis_url)
        self._clock = clock
        self._local_buckets: dict[str, deque[float]] = {}
        self._local_lock = asyncio.Lock()

    def _get_client(self) -> Any | None:
        if self._client is None and self._redis_url:
            import redis.asyncio as aioredis

            self._client = aioredis.from_url(self._redis_url, decode_responses=True)
        return self._client

    def _redis_key(self, key: str) -> str:
        return f"{self.key_prefix}{key}"

    async def _allow_redis(self, key: str, cost: int) -> RateLimitDecision | None:
        client = self._get_client()
        if client is None:
            return None
        now_ms = int(self._clock() * 1000)
        window_ms = int(self.window_s * 1000)
        member_prefix = f"{now_ms}:{uuid.uuid4().hex[:8]}"
        try:
            result = await client.eval(
                _SLIDING_WINDOW_LUA,
                1,
                self._redis_key(key),
                now_ms,
                window_ms,
                self.max_requests,
                cost,
                member_prefix,
            )
            allowed = bool(int(result[0]))
            remaining = int(result[1])
            retry_after_s = round(int(result[2]) / 1000.0, 3)
            return RateLimitDecision(
                allowed=allowed,
                remaining=remaining,
                retry_after_s=retry_after_s,
                backend="redis",
            )
        except Exception as exc:
            logger.warning("redis rate limiter unavailable, falling back to local limiter: %s", exc)
            return None

    async def _allow_local(self, key: str, cost: int) -> RateLimitDecision:
        now = self._clock()
        cutoff = now - self.window_s
        async with self._local_lock:
            bucket = self._local_buckets.setdefault(key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) + cost > self.max_requests:
                retry_after = max(0.0, (bucket[0] + self.window_s) - now) if bucket else self.window_s
                return RateLimitDecision(
                    allowed=False,
                    remaining=max(0, self.max_requests - len(bucket)),
                    retry_after_s=round(retry_after, 3),
                    backend="local",
                )
            for _ in range(cost):
                bucket.append(now)
            remaining = max(0, self.max_requests - len(bucket))
            return RateLimitDecision(
                allowed=True,
                remaining=remaining,
                retry_after_s=0.0,
                backend="local",
            )

    async def allow(self, key: str, *, cost: int = 1) -> RateLimitDecision:
        """Check and consume ``cost`` tokens for ``key``."""
        if cost <= 0:
            raise ValueError("cost must be positive")
        decision = await self._allow_redis(key, cost)
        if decision is not None:
            return decision
        return await self._allow_local(key, cost)

    async def acquire(
        self,
        key: str,
        *,
        cost: int = 1,
        timeout_s: float | None = None,
    ) -> RateLimitDecision:
        """Wait until a slot is available (up to ``timeout_s``) and return the final decision."""
        deadline = None if timeout_s is None else (time.monotonic() + timeout_s)
        while True:
            decision = await self.allow(key, cost=cost)
            if decision.allowed:
                return decision
            sleep_for = max(0.01, min(decision.retry_after_s or 0.05, 1.0))
            if deadline is not None:
                remaining_time = deadline - time.monotonic()
                if remaining_time <= 0:
                    return decision
                sleep_for = min(sleep_for, remaining_time)
            await asyncio.sleep(sleep_for)

    async def reset(self, key: str) -> None:
        async with self._local_lock:
            self._local_buckets.pop(key, None)
        client = self._get_client()
        if client is not None:
            try:
                await client.delete(self._redis_key(key))
            except Exception as exc:
                logger.warning("redis rate limiter reset failed for %s: %s", key, exc)

    async def aclose(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None
