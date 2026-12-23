"""
MONTA — Checkpointing
=======================
Redis-backed checkpoint persistence for LangGraph state recovery,
with automatic in-memory fallback when Redis is unavailable.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import time
import uuid
from typing import Any, Optional

logger = logging.getLogger("monta.orchestration.checkpoints")


def _json_dumps(payload: Any) -> str:
    return json.dumps(payload, default=str, separators=(",", ":"))


class CheckpointStore:
    """Persist and restore graph state checkpoints by thread_id / project_id.

    Uses ``redis.asyncio`` when reachable and falls back cleanly to an
    in-memory store when Redis is unavailable or raises a connection error.
    """

    def __init__(
        self,
        redis_url: Optional[str] = None,
        namespace: str = "monta:checkpoints",
        ttl_seconds: Optional[int] = 7 * 24 * 3600,
        redis_client: Optional[Any] = None,
    ):
        self.redis_url = redis_url or os.getenv("REDIS_URL", "redis://localhost:6379/0")
        self.namespace = namespace.rstrip(":")
        self.ttl_seconds = ttl_seconds
        self._redis = redis_client
        self._owns_client = redis_client is None
        self._fallback_active = False

        # In-memory fallback storage:
        # thread_id -> {checkpoint_id: record_dict}
        self._memory: dict[str, dict[str, dict[str, Any]]] = {}
        # thread_id -> ordered list of checkpoint_ids
        self._memory_order: dict[str, list[str]] = {}
        # project_id -> set of thread_ids
        self._memory_projects: dict[str, set[str]] = {}

    @property
    def using_fallback(self) -> bool:
        """True when operations are currently served by the in-memory fallback."""
        return self._fallback_active

    def _cp_key(self, thread_id: str, checkpoint_id: str) -> str:
        return f"{self.namespace}:cp:{thread_id}:{checkpoint_id}"

    def _thread_index_key(self, thread_id: str) -> str:
        return f"{self.namespace}:thread:{thread_id}:ids"

    def _project_index_key(self, project_id: str) -> str:
        return f"{self.namespace}:project:{project_id}:threads"

    def _all_threads_key(self) -> str:
        return f"{self.namespace}:threads"

    async def _get_redis(self) -> Optional[Any]:
        if self._fallback_active:
            return None
        if self._redis is None:
            try:
                import redis.asyncio as aioredis
            except ImportError:
                logger.warning("redis.asyncio not installed; using in-memory checkpoint fallback")
                self._fallback_active = True
                return None
            self._redis = aioredis.from_url(
                self.redis_url,
                decode_responses=True,
                socket_connect_timeout=1.0,
                socket_timeout=2.0,
            )
            self._owns_client = True
        return self._redis

    def _activate_fallback(self, exc: Exception) -> None:
        if not self._fallback_active:
            logger.warning("Redis unavailable (%s); falling back to in-memory checkpoints", exc)
        self._fallback_active = True

    # ------------------------------------------------------------------
    # Public async API
    # ------------------------------------------------------------------

    async def save(
        self,
        thread_id: str,
        state: dict[str, Any],
        *,
        project_id: Optional[str] = None,
        checkpoint_id: Optional[str] = None,
        step: Optional[str] = None,
    ) -> dict[str, Any]:
        """Save a graph state snapshot for ``thread_id``."""
        if not thread_id:
            raise ValueError("thread_id must be a non-empty string")

        cp_id = checkpoint_id or uuid.uuid4().hex
        resolved_project = project_id or (state.get("project_id") if isinstance(state, dict) else None)
        now = time.time()
        # Round-trip through JSON so saved state is always serializable and isolated
        serialized_state = json.loads(_json_dumps(state))
        record: dict[str, Any] = {
            "checkpoint_id": cp_id,
            "thread_id": thread_id,
            "project_id": resolved_project,
            "step": step,
            "created_at": now,
            "state": serialized_state,
        }

        client = await self._get_redis()
        if client is not None:
            try:
                cp_key = self._cp_key(thread_id, cp_id)
                thread_key = self._thread_index_key(thread_id)
                payload = _json_dumps(record)

                if self.ttl_seconds:
                    await client.set(cp_key, payload, ex=self.ttl_seconds)
                else:
                    await client.set(cp_key, payload)
                await client.zadd(thread_key, {cp_id: now})
                await client.sadd(self._all_threads_key(), thread_id)
                if resolved_project:
                    await client.sadd(self._project_index_key(str(resolved_project)), thread_id)
                return copy.deepcopy(record)
            except Exception as exc:
                self._activate_fallback(exc)

        return self._save_memory(record)

    async def load(
        self,
        thread_id: str,
        checkpoint_id: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        """Load the latest (or specific) checkpoint for ``thread_id``."""
        if not thread_id:
            return None

        client = await self._get_redis()
        if client is not None:
            try:
                cp_id = checkpoint_id
                if cp_id is None:
                    ids = await client.zrevrange(self._thread_index_key(thread_id), 0, 0)
                    if not ids:
                        return None
                    cp_id = ids[0]
                raw = await client.get(self._cp_key(thread_id, cp_id))
                if raw is None:
                    return None
                return json.loads(raw)
            except Exception as exc:
                self._activate_fallback(exc)

        return self._load_memory(thread_id, checkpoint_id)

    async def list_checkpoints(
        self,
        *,
        thread_id: Optional[str] = None,
        project_id: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """List saved checkpoints filtered by ``thread_id`` and/or ``project_id``."""
        client = await self._get_redis()
        if client is not None:
            try:
                if thread_id:
                    thread_ids = [thread_id]
                elif project_id:
                    members = await client.smembers(self._project_index_key(project_id))
                    thread_ids = sorted(members)
                else:
                    members = await client.smembers(self._all_threads_key())
                    thread_ids = sorted(members)

                results: list[dict[str, Any]] = []
                for tid in thread_ids:
                    cp_ids = await client.zrange(self._thread_index_key(tid), 0, -1)
                    for cid in cp_ids:
                        raw = await client.get(self._cp_key(tid, cid))
                        if raw is None:
                            continue
                        rec = json.loads(raw)
                        if project_id and rec.get("project_id") != project_id:
                            continue
                        results.append(rec)
                results.sort(key=lambda r: r.get("created_at", 0.0))
                return results
            except Exception as exc:
                self._activate_fallback(exc)

        return self._list_memory(thread_id=thread_id, project_id=project_id)

    async def delete(
        self,
        thread_id: str,
        checkpoint_id: Optional[str] = None,
    ) -> int:
        """Delete a single checkpoint or all checkpoints for ``thread_id``."""
        if not thread_id:
            return 0

        client = await self._get_redis()
        if client is not None:
            try:
                thread_key = self._thread_index_key(thread_id)
                if checkpoint_id is not None:
                    deleted = await client.delete(self._cp_key(thread_id, checkpoint_id))
                    await client.zrem(thread_key, checkpoint_id)
                    remaining = await client.zcard(thread_key)
                    if remaining == 0:
                        await client.srem(self._all_threads_key(), thread_id)
                    return int(deleted)

                cp_ids = await client.zrange(thread_key, 0, -1)
                project_ids: set[str] = set()
                keys_to_delete: list[str] = []
                for cid in cp_ids:
                    key = self._cp_key(thread_id, cid)
                    raw = await client.get(key)
                    if raw:
                        rec = json.loads(raw)
                        if rec.get("project_id"):
                            project_ids.add(str(rec["project_id"]))
                    keys_to_delete.append(key)

                deleted_count = 0
                if keys_to_delete:
                    deleted_count = int(await client.delete(*keys_to_delete))
                await client.delete(thread_key)
                await client.srem(self._all_threads_key(), thread_id)
                for pid in project_ids:
                    await client.srem(self._project_index_key(pid), thread_id)
                return deleted_count
            except Exception as exc:
                self._activate_fallback(exc)

        return self._delete_memory(thread_id, checkpoint_id)

    async def close(self) -> None:
        """Close the underlying Redis client if owned by this store."""
        if self._redis is not None and self._owns_client:
            close_fn = getattr(self._redis, "aclose", None) or getattr(self._redis, "close", None)
            if close_fn is not None:
                res = close_fn()
                if hasattr(res, "__await__"):
                    await res
            self._redis = None

    # ------------------------------------------------------------------
    # In-memory fallback helpers
    # ------------------------------------------------------------------

    def _save_memory(self, record: dict[str, Any]) -> dict[str, Any]:
        tid = record["thread_id"]
        cid = record["checkpoint_id"]
        bucket = self._memory.setdefault(tid, {})
        bucket[cid] = copy.deepcopy(record)
        order = self._memory_order.setdefault(tid, [])
        if cid in order:
            order.remove(cid)
        order.append(cid)
        if record.get("project_id"):
            self._memory_projects.setdefault(str(record["project_id"]), set()).add(tid)
        return copy.deepcopy(record)

    def _load_memory(self, thread_id: str, checkpoint_id: Optional[str]) -> Optional[dict[str, Any]]:
        bucket = self._memory.get(thread_id)
        if not bucket:
            return None
        if checkpoint_id is not None:
            rec = bucket.get(checkpoint_id)
            return copy.deepcopy(rec) if rec is not None else None
        order = self._memory_order.get(thread_id, [])
        if not order:
            return None
        return copy.deepcopy(bucket.get(order[-1]))

    def _list_memory(
        self,
        *,
        thread_id: Optional[str] = None,
        project_id: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        if thread_id:
            thread_ids = [thread_id] if thread_id in self._memory else []
        elif project_id:
            thread_ids = sorted(self._memory_projects.get(project_id, set()))
        else:
            thread_ids = sorted(self._memory.keys())

        results: list[dict[str, Any]] = []
        for tid in thread_ids:
            bucket = self._memory.get(tid, {})
            for cid in self._memory_order.get(tid, []):
                rec = bucket.get(cid)
                if rec is None:
                    continue
                if project_id and rec.get("project_id") != project_id:
                    continue
                results.append(copy.deepcopy(rec))
        results.sort(key=lambda r: r.get("created_at", 0.0))
        return results

    def _delete_memory(self, thread_id: str, checkpoint_id: Optional[str]) -> int:
        bucket = self._memory.get(thread_id)
        if not bucket:
            return 0
        if checkpoint_id is not None:
            if checkpoint_id not in bucket:
                return 0
            del bucket[checkpoint_id]
            order = self._memory_order.get(thread_id, [])
            if checkpoint_id in order:
                order.remove(checkpoint_id)
            if not bucket:
                self._memory.pop(thread_id, None)
                self._memory_order.pop(thread_id, None)
                for threads in self._memory_projects.values():
                    threads.discard(thread_id)
            return 1

        count = len(bucket)
        self._memory.pop(thread_id, None)
        self._memory_order.pop(thread_id, None)
        for threads in self._memory_projects.values():
            threads.discard(thread_id)
        return count


_default_store: Optional[CheckpointStore] = None


def get_checkpoint_store(redis_url: Optional[str] = None) -> CheckpointStore:
    """Return a shared CheckpointStore instance (or create a new one if redis_url is given)."""
    global _default_store
    if redis_url is not None:
        return CheckpointStore(redis_url=redis_url)
    if _default_store is None:
        _default_store = CheckpointStore()
    return _default_store
