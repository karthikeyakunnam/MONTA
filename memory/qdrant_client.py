"""
MONTA — Qdrant Client
========================
Vector database client for semantic memory.

Connects to a real Qdrant server when ``qdrant-client`` is installed and the
server is reachable; otherwise transparently falls back to an in-memory
cosine-similarity vector store so upsert/search always works offline and in tests.
"""

import asyncio
import json
import logging
import tempfile
import uuid
from pathlib import Path
from typing import Any, Optional, Sequence

from memory.embeddings import cosine_similarity

logger = logging.getLogger("monta.memory.qdrant")


def _matches_filter(payload: dict[str, Any], payload_filter: Optional[dict[str, Any]]) -> bool:
    if not payload_filter:
        return True
    for key, expected in payload_filter.items():
        if payload.get(key) != expected:
            return False
    return True


def _qdrant_point_id(raw_id: str) -> str:
    """Convert arbitrary string IDs into deterministic UUID strings for Qdrant."""
    try:
        return str(uuid.UUID(str(raw_id)))
    except ValueError:
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"monta:{raw_id}"))


class MontaQdrantClient:
    """Qdrant vector database client with automatic in-memory cosine-similarity fallback."""

    def __init__(
        self,
        host: str = "localhost",
        port: int = 6333,
        collection: str = "monta_memory",
        api_key: Optional[str] = None,
        url: Optional[str] = None,
        timeout: float = 2.0,
        force_fallback: bool = False,
        persist_path: Optional[str | Path] = None,
    ):
        self.host = host
        self.port = port
        self.collection = collection
        self.api_key = api_key
        self.url = url
        self.timeout = timeout
        self.persist_path: Optional[Path] = Path(persist_path) if persist_path is not None else None

        self._client: Any = None
        self.using_fallback: bool = True
        # collection_name -> {id: (vector, payload)}
        self._fallback_collections: dict[str, dict[str, tuple[list[float], dict[str, Any]]]] = {
            collection: {}
        }
        self._vector_sizes: dict[str, int] = {}

        if self.persist_path is not None:
            self._load_persisted()

        if not force_fallback:
            self._try_connect()

    def _load_persisted(self) -> None:
        if self.persist_path is None or not self.persist_path.is_file():
            return
        try:
            raw = json.loads(self.persist_path.read_text(encoding="utf-8"))
            for col_name, items in raw.get("collections", {}).items():
                col_store: dict[str, tuple[list[float], dict[str, Any]]] = {}
                for item_id, entry in items.items():
                    col_store[str(item_id)] = ([float(x) for x in entry["vector"]], dict(entry.get("payload", {})))
                self._fallback_collections[col_name] = col_store
            for col_name, size in raw.get("vector_sizes", {}).items():
                self._vector_sizes[col_name] = int(size)
        except Exception as exc:
            logger.warning("Failed to load persisted fallback Qdrant store %s: %s", self.persist_path, exc)

    def _save_persisted(self) -> None:
        if self.persist_path is None:
            return
        self.persist_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "vector_sizes": self._vector_sizes,
            "collections": {
                col_name: {
                    item_id: {"vector": vec, "payload": meta}
                    for item_id, (vec, meta) in items.items()
                }
                for col_name, items in self._fallback_collections.items()
            },
        }
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=self.persist_path.parent,
            prefix="qdrant_mem_",
            suffix=".tmp",
            delete=False,
        ) as handle:
            json.dump(payload, handle)
            tmp_path = Path(handle.name)
        tmp_path.replace(self.persist_path)

    def _try_connect(self) -> None:
        try:
            from qdrant_client import QdrantClient  # type: ignore

            kwargs: dict[str, Any] = {"timeout": self.timeout}
            if self.api_key:
                kwargs["api_key"] = self.api_key
            if self.url:
                client = QdrantClient(url=self.url, **kwargs)
            else:
                client = QdrantClient(host=self.host, port=self.port, **kwargs)
            # Verify server reachability
            client.get_collections()
            self._client = client
            self.using_fallback = False
            logger.info("Connected to Qdrant at %s:%s (collection=%s)", self.host, self.port, self.collection)
        except Exception as exc:
            self._client = None
            self.using_fallback = True
            logger.debug("Qdrant unavailable (%s); using in-memory cosine fallback store", exc)

    async def setup_collection(self, vector_size: int = 384) -> bool:
        """Create collection if it doesn't exist."""
        self._vector_sizes[self.collection] = int(vector_size)
        self._fallback_collections.setdefault(self.collection, {})

        if not self.using_fallback and self._client is not None:
            try:
                from qdrant_client.models import Distance, VectorParams  # type: ignore

                def _ensure():
                    existing = {c.name for c in self._client.get_collections().collections}
                    if self.collection not in existing:
                        self._client.create_collection(
                            collection_name=self.collection,
                            vectors_config=VectorParams(size=int(vector_size), distance=Distance.COSINE),
                        )

                await asyncio.to_thread(_ensure)
                return True
            except Exception as exc:
                logger.warning("Qdrant setup_collection failed (%s); switching to in-memory fallback", exc)
                self.using_fallback = True
        return True

    async def store_embedding(
        self,
        id: str,
        vector: Sequence[float],
        payload: Optional[dict[str, Any]] = None,
        *,
        tenant_id: Optional[str] = None,
    ) -> bool:
        """Upsert a vector embedding with metadata and optional tenant isolation tag."""
        vec = [float(x) for x in vector]
        if not vec:
            raise ValueError("Embedding vector cannot be empty")
        meta = dict(payload or {})
        meta.setdefault("_monta_id", str(id))
        if tenant_id is not None:
            cleaned_tenant = str(tenant_id).strip()
            if not cleaned_tenant:
                raise ValueError("tenant_id cannot be empty")
            meta["tenant_id"] = cleaned_tenant

        if not self.using_fallback and self._client is not None:
            try:
                from qdrant_client.models import PointStruct  # type: ignore

                point = PointStruct(id=_qdrant_point_id(str(id)), vector=vec, payload=meta)
                await asyncio.to_thread(
                    self._client.upsert,
                    collection_name=self.collection,
                    points=[point],
                )
                return True
            except Exception as exc:
                logger.warning("Qdrant upsert failed (%s); falling back to in-memory store", exc)
                self.using_fallback = True

        store = self._fallback_collections.setdefault(self.collection, {})
        store[str(id)] = (vec, meta)
        self._save_persisted()
        return True

    async def search_similar(
        self,
        vector: Sequence[float],
        limit: int = 10,
        score_threshold: Optional[float] = None,
        payload_filter: Optional[dict[str, Any]] = None,
        *,
        tenant_id: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """Search for similar vectors by cosine similarity, enforcing ``tenant_id`` when given."""
        query_vec = [float(x) for x in vector]
        if not query_vec or limit <= 0:
            return []

        effective_filter: dict[str, Any] = dict(payload_filter) if payload_filter else {}
        cleaned_tenant: Optional[str] = None
        if tenant_id is not None:
            cleaned_tenant = str(tenant_id).strip()
            if not cleaned_tenant:
                raise ValueError("tenant_id cannot be empty")
            # Always override any caller-supplied tenant_id in payload_filter
            effective_filter["tenant_id"] = cleaned_tenant

        if not self.using_fallback and self._client is not None:
            try:
                q_filter = None
                if effective_filter:
                    from qdrant_client.models import FieldCondition, Filter, MatchValue  # type: ignore

                    q_filter = Filter(
                        must=[
                            FieldCondition(key=k, match=MatchValue(value=v))
                            for k, v in effective_filter.items()
                        ]
                    )

                def _search():
                    if hasattr(self._client, "query_points"):
                        resp = self._client.query_points(
                            collection_name=self.collection,
                            query=query_vec,
                            limit=limit,
                            score_threshold=score_threshold,
                            query_filter=q_filter,
                        )
                        return resp.points
                    return self._client.search(
                        collection_name=self.collection,
                        query_vector=query_vec,
                        limit=limit,
                        score_threshold=score_threshold,
                        query_filter=q_filter,
                    )

                hits = await asyncio.to_thread(_search)
                results: list[dict[str, Any]] = []
                for h in hits:
                    pl = dict(getattr(h, "payload", None) or {})
                    orig_id = pl.get("_monta_id", str(h.id))
                    clean_pl = {k: v for k, v in pl.items() if k != "_monta_id"}
                    if cleaned_tenant is not None and clean_pl.get("tenant_id") != cleaned_tenant:
                        continue
                    results.append({
                        "id": orig_id,
                        "score": float(h.score),
                        "payload": clean_pl,
                    })
                return results
            except Exception as exc:
                logger.warning("Qdrant search failed (%s); falling back to in-memory store", exc)
                self.using_fallback = True

        store = self._fallback_collections.get(self.collection, {})
        scored: list[dict[str, Any]] = []
        for item_id, (vec, meta) in store.items():
            clean_meta = {k: v for k, v in meta.items() if k != "_monta_id"}
            if not _matches_filter(clean_meta, effective_filter or None):
                continue
            if cleaned_tenant is not None and clean_meta.get("tenant_id") != cleaned_tenant:
                continue
            score = cosine_similarity(query_vec, vec)
            if score_threshold is not None and score < score_threshold:
                continue
            scored.append({"id": item_id, "score": round(float(score), 6), "payload": clean_meta})

        scored.sort(key=lambda r: r["score"], reverse=True)
        return scored[:limit]

    async def delete_embedding(self, id: str) -> bool:
        """Delete a stored embedding by ID."""
        if not self.using_fallback and self._client is not None:
            try:
                from qdrant_client.models import PointIdsList  # type: ignore

                await asyncio.to_thread(
                    self._client.delete,
                    collection_name=self.collection,
                    points_selector=PointIdsList(points=[_qdrant_point_id(str(id))]),
                )
                return True
            except Exception as exc:
                logger.warning("Qdrant delete failed (%s); falling back to in-memory store", exc)
                self.using_fallback = True

        store = self._fallback_collections.get(self.collection, {})
        deleted = store.pop(str(id), None) is not None
        if deleted:
            self._save_persisted()
        return deleted

    async def count(self) -> int:
        """Return number of stored embeddings in the active collection."""
        if not self.using_fallback and self._client is not None:
            try:
                res = await asyncio.to_thread(self._client.count, collection_name=self.collection)
                return int(res.count)
            except Exception:
                self.using_fallback = True
        return len(self._fallback_collections.get(self.collection, {}))
