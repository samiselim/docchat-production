"""Local CPU embeddings via fastembed (ONNX) — no external API, no quota.

`EMBEDDING_PROVIDER=fake` gives deterministic hash-based vectors for fast, offline tests.
"""

import hashlib
import logging
import math
import re
import threading
from functools import lru_cache
from typing import Protocol

from app.config import get_settings

log = logging.getLogger(__name__)

EMBEDDING_DIM = 384  # BAAI/bge-small-en-v1.5; the DB column is sized to match.


class Embedder(Protocol):
    dim: int

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class FastEmbedEmbedder:
    def __init__(self, model_name: str, cache_dir: str | None) -> None:
        from fastembed import TextEmbedding

        log.info("loading embedding model", extra={"model": model_name})
        self._model = TextEmbedding(model_name=model_name, cache_dir=cache_dir)
        self._lock = threading.Lock()  # ONNX session is shared; serialize to bound memory.
        self.dim = EMBEDDING_DIM

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        with self._lock:
            return [v.tolist() for v in self._model.passage_embed(texts, batch_size=32)]

    def embed_query(self, text: str) -> list[float]:
        with self._lock:
            return next(iter(self._model.query_embed([text]))).tolist()


class FakeEmbedder:
    """Bag-of-words hashing embedder: similar texts share tokens -> similar vectors."""

    dim = EMBEDDING_DIM

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * self.dim
        for tok in re.findall(r"[a-z0-9]+", text.lower()):
            h = int.from_bytes(hashlib.blake2b(tok.encode(), digest_size=8).digest(), "big")
            v[h % self.dim] += 1.0
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


@lru_cache
def get_embedder() -> Embedder:
    s = get_settings()
    if s.embedding_provider == "fake":
        return FakeEmbedder()
    if s.embedding_provider == "fastembed":
        return FastEmbedEmbedder(s.embedding_model, s.embedding_cache_dir)
    raise ValueError(f"Unknown EMBEDDING_PROVIDER: {s.embedding_provider}")
