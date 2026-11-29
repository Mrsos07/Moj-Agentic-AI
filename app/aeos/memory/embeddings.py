"""Unified embedding pipeline for memory: batching, cache, rate limit, retries, model/dimension checks.

Every vector leaves this module tagged with the model that produced it and its dimension, so a row
embedded by an older model is never compared with, or indexed next to, vectors of the current one.
The provider comes from ``topic_intel.embedder_factory`` (tests replace it; production uses resolve_llm()).
"""
from __future__ import annotations

import hashlib
import logging
import math
import os
import threading
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence

logger = logging.getLogger("aeos.memory.embeddings")


class EmbeddingError(RuntimeError):
    pass


@dataclass
class Embedded:
    vectors: List[List[float]]
    model: str
    dim: int


def _int(name: str, default: int) -> int:
    try:
        return max(int(os.getenv(name, str(default))), 0)
    except ValueError:
        return default


class _RateLimiter:
    """Token bucket: at most ``rpm`` provider calls per minute across threads (0 = unlimited)."""

    def __init__(self, rpm: int) -> None:
        self.rpm, self._tokens, self._at, self._lock = rpm, float(rpm), time.monotonic(), threading.Lock()

    def wait(self, budget: float) -> bool:
        if not self.rpm:
            return True
        deadline = time.monotonic() + budget
        while True:
            with self._lock:
                now = time.monotonic()
                self._tokens = min(self.rpm, self._tokens + (now - self._at) * self.rpm / 60.0)
                self._at = now
                if self._tokens >= 1:
                    self._tokens -= 1
                    return True
                delay = (1 - self._tokens) * 60.0 / self.rpm
            if time.monotonic() + delay > deadline:
                return False
            time.sleep(delay)


class EmbeddingPipeline:
    def __init__(self) -> None:
        self.batch = max(_int("MEMORY_EMBED_BATCH", 64), 1)
        self.retries = _int("MEMORY_EMBED_RETRIES", 3)
        self.max_chars = max(_int("MEMORY_EMBED_MAX_CHARS", 2000), 1)
        self.limiter = _RateLimiter(_int("MEMORY_EMBED_RPM", 120))
        self._dims: Dict[str, int] = {}
        self._lock = threading.Lock()
        self.counters: Dict[str, int] = {"calls": 0, "texts": 0, "cache_hits": 0, "retries": 0, "failures": 0}

    def _provider(self):
        from app.aeos.employee import topic_intel

        return topic_intel.embedder_factory(), topic_intel._CACHE

    def current_model(self) -> Optional[str]:
        embed, _ = self._provider()
        return (getattr(embed, "model", "") or "default") if embed is not None else None

    def dim_of(self, model: str) -> Optional[int]:
        return self._dims.get(model)

    def _check(self, model: str, vectors: List[List[float]]) -> int:
        dims = {len(v) for v in vectors}
        if len(dims) != 1 or 0 in dims:
            raise EmbeddingError(f"inconsistent embedding dimensions from {model}: {sorted(dims)}")
        dim = dims.pop()
        if any(not all(math.isfinite(x) for x in v) for v in vectors):
            raise EmbeddingError(f"non-finite values in embeddings from {model}")
        expected = int(os.getenv("MEMORY_EMBED_DIM", "0") or 0)
        with self._lock:
            known = self._dims.setdefault(model, dim)
        if dim != known or (expected and dim != expected):
            raise EmbeddingError(f"{model} returned dimension {dim}, expected {expected or known}")
        return dim

    def embed(self, texts: Sequence[str], *, retries: Optional[int] = None,
              budget_s: float = 30.0) -> Optional[Embedded]:
        """Vectors for ``texts`` in order, or None if no provider is configured or it keeps failing."""
        embed, cache = self._provider()
        if embed is None or not texts:
            return None
        model = getattr(embed, "model", "") or "default"
        texts = [(t or "")[: self.max_chars] for t in texts]
        keys = [hashlib.sha1(f"{model}|{t}".encode("utf-8")).hexdigest() for t in texts]
        missing = [i for i, k in enumerate(keys) if cache.get(k) is None]
        self.counters["cache_hits"] += len(texts) - len(missing)
        retries = self.retries if retries is None else retries
        for start in range(0, len(missing), self.batch):
            chunk = missing[start:start + self.batch]
            for attempt in range(retries + 1):
                if not self.limiter.wait(budget_s):
                    self.counters["failures"] += 1
                    return None
                try:
                    self.counters["calls"] += 1
                    vecs = embed([texts[i] for i in chunk])
                    if len(vecs) != len(chunk):
                        raise EmbeddingError(f"{model} returned {len(vecs)} vectors for {len(chunk)} texts")
                    self._check(model, vecs)
                    break
                except EmbeddingError:
                    self.counters["failures"] += 1
                    raise
                except Exception as exc:  # noqa: BLE001 - provider/network errors are retried
                    if attempt >= retries:
                        self.counters["failures"] += 1
                        logger.warning("embeddings unavailable after %d attempts: %s", attempt + 1, exc)
                        return None
                    self.counters["retries"] += 1
                    time.sleep(min(0.5 * 2 ** attempt, 8.0))
            self.counters["texts"] += len(chunk)
            for i, v in zip(chunk, vecs):
                cache.put(keys[i], v)
        vectors = [cache.get(k) for k in keys]
        return Embedded(vectors, model, self._check(model, vectors))

    def embed_one(self, text: str, **kw) -> Optional[Embedded]:
        try:
            return self.embed([text], **kw)
        except EmbeddingError:
            logger.exception("embedding rejected")
            return None


_pipeline: Optional[EmbeddingPipeline] = None
_plock = threading.Lock()


def pipeline() -> EmbeddingPipeline:
    global _pipeline
    with _plock:
        if _pipeline is None:
            _pipeline = EmbeddingPipeline()
        return _pipeline


def reset() -> None:
    global _pipeline
    with _plock:
        _pipeline = None
