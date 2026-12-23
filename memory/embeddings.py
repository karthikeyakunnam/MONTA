"""
MONTA — Embedding Generator
==============================
Generates fixed-size L2-normalized semantic embeddings for text and video
descriptions.

Backends:
  1. ``sentence-transformers`` when installed and loadable (e.g. all-MiniLM-L6-v2).
  2. Deterministic offline normalized hashing / n-gram vector fallback so
     semantic search works out of the box with zero downloads or network access.
"""

import asyncio
import hashlib
import logging
import math
import re
import unicodedata
from typing import Optional, Sequence

logger = logging.getLogger("monta.memory.embeddings")

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """Compute cosine similarity between two equal-length vectors."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def _hash_feature(feature: str, dimension: int) -> tuple[int, float]:
    """Deterministically hash a string feature to (bucket_index, sign)."""
    digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
    val = int.from_bytes(digest, "little")
    idx = (val >> 1) % dimension
    sign = 1.0 if (val & 1) == 0 else -1.0
    return idx, sign


def _hash_ngram_embed(text: str, dimension: int) -> list[float]:
    """Deterministic L2-normalized signed feature-hashing vector over word & char n-grams."""
    cleaned = unicodedata.normalize("NFKC", (text or "")).lower().strip()
    if not cleaned:
        return [0.0] * dimension

    tokens = _TOKEN_RE.findall(cleaned)
    if not tokens:
        return [0.0] * dimension

    vec = [0.0] * dimension

    # Word unigrams (strongest weight)
    for tok in tokens:
        idx, sign = _hash_feature(f"w:{tok}", dimension)
        vec[idx] += sign * 2.0

        # Character 3-grams & 4-grams capture morphology and typos
        padded = f"<{tok}>"
        for n in (3, 4):
            if len(padded) >= n:
                for i in range(len(padded) - n + 1):
                    idx, sign = _hash_feature(f"c{n}:{padded[i:i + n]}", dimension)
                    vec[idx] += sign * 0.6

    # Word bigrams capture short phrases
    for i in range(len(tokens) - 1):
        idx, sign = _hash_feature(f"b:{tokens[i]}_{tokens[i + 1]}", dimension)
        vec[idx] += sign * 1.4

    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0.0:
        inv = 1.0 / norm
        vec = [v * inv for v in vec]
    return vec


class EmbeddingGenerator:
    """Generate L2-normalized embeddings for text and video descriptions."""

    def __init__(
        self,
        model_name: str = "all-MiniLM-L6-v2",
        dimension: int = 384,
        use_transformer: Optional[bool] = None,
    ):
        self.model_name = model_name
        self.dimension = int(dimension)
        self._model = None
        self.backend = "hash_ngram"

        if use_transformer is not False:
            self._try_load_transformer()

    def _try_load_transformer(self) -> None:
        try:
            from sentence_transformers import SentenceTransformer  # type: ignore

            model = SentenceTransformer(self.model_name)
            dim = model.get_sentence_embedding_dimension()
            self._model = model
            if dim:
                self.dimension = int(dim)
            self.backend = "sentence_transformers"
            logger.info("Loaded sentence-transformers model '%s' (dim=%d)", self.model_name, self.dimension)
        except Exception as exc:
            self._model = None
            self.backend = "hash_ngram"
            logger.debug("Using deterministic hash_ngram embedding fallback (%s)", exc)

    def embed_text_sync(self, text: str) -> list[float]:
        """Synchronously generate a normalized embedding for a single text."""
        if self._model is not None:
            vec = self._model.encode(text or "", normalize_embeddings=True)
            return [float(x) for x in vec.tolist()]
        return _hash_ngram_embed(text or "", self.dimension)

    def embed_batch_sync(self, texts: Sequence[str]) -> list[list[float]]:
        """Synchronously generate normalized embeddings for a batch of texts."""
        items = [t or "" for t in texts]
        if not items:
            return []
        if self._model is not None:
            vecs = self._model.encode(items, normalize_embeddings=True)
            return [[float(x) for x in row] for row in vecs.tolist()]
        return [_hash_ngram_embed(t, self.dimension) for t in items]

    async def embed_text(self, text: str) -> list[float]:
        """Generate embedding for text."""
        if self._model is not None:
            return await asyncio.to_thread(self.embed_text_sync, text)
        return self.embed_text_sync(text)

    async def embed_batch(self, texts: Sequence[str]) -> list[list[float]]:
        """Generate embeddings for a batch of texts."""
        if self._model is not None:
            return await asyncio.to_thread(self.embed_batch_sync, texts)
        return self.embed_batch_sync(texts)
