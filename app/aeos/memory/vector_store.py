"""QdrantMemoryStore — the semantic index over memory rows that live in PostgreSQL.

- One collection per embedding model and dimension (``<prefix>__<model>__<dim>``), so changing the model
  builds a new collection beside the old one instead of mixing incompatible vectors.
- Stable point IDs: ``uuid5(agent:<id>)`` / ``uuid5(layer:<id>)``; re-indexing the same row is idempotent.
- Every point carries ``scope``, ``user_id`` and ``employee_id``; every search filters on the caller's
  authorized scopes. Qdrant only proposes candidates: callers re-read the rows from PostgreSQL with the
  ownership and status filters, so a stale point can never leak or resurrect a memory.
- Unavailable (no ``QDRANT_URL``, down, or failing) ⇒ ``available`` is False for a cool-down and callers fall
  back to PostgreSQL full-text search.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
import uuid
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger("aeos.memory.qdrant")

_NS = uuid.UUID("5b0c3e8a-6a43-4c3e-9d0e-6d6f6a2d6d65")
_KEYWORDS = ("scope", "employee_id", "record_table", "kind", "layer", "trust_level", "source_type")
_COOLDOWN = 30.0


def point_id(table: str, record_id: int) -> str:
    return str(uuid.uuid5(_NS, f"{table}:{int(record_id)}"))


def _slug(model: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (model or "default").lower()).strip("_")[:80] or "default"


class QdrantMemoryStore:
    def __init__(self, url: Optional[str] = None, api_key: Optional[str] = None,
                 prefix: Optional[str] = None, timeout: float = 5.0) -> None:
        self.url = (url if url is not None else os.getenv("QDRANT_URL", "")).strip()
        self.api_key = (api_key if api_key is not None else os.getenv("QDRANT_API_KEY", "")).strip() or None
        self.prefix = _slug(prefix or os.getenv("MEMORY_QDRANT_PREFIX", "moj_memory"))
        self.timeout = timeout
        self._client = None
        self._known: set = set()
        self._down_until = 0.0
        self._lock = threading.Lock()
        self.counters: Dict[str, int] = {"upserted": 0, "deleted": 0, "searches": 0, "failures": 0, "fallbacks": 0}

    # ── connection / health ──
    @property
    def configured(self) -> bool:
        return bool(self.url)

    def _get(self):
        if self._client is None:
            from qdrant_client import QdrantClient

            self._client = QdrantClient(url=self.url, api_key=self.api_key, timeout=self.timeout,
                                        prefer_grpc=False, check_compatibility=False)
        return self._client

    def _failed(self, exc: Exception, what: str) -> None:
        self.counters["failures"] += 1
        self._down_until = time.monotonic() + _COOLDOWN
        logger.warning("qdrant %s failed (fallback for %ds): %s", what, int(_COOLDOWN), exc)

    @property
    def available(self) -> bool:
        return self.configured and time.monotonic() >= self._down_until

    def health(self) -> Dict[str, Any]:
        if not self.configured:
            return {"ok": False, "reason": "QDRANT_URL not set"}
        try:
            names = [c.name for c in self._get().get_collections().collections if c.name.startswith(self.prefix + "__")]
            self._down_until = 0.0
            return {"ok": True, "collections": names}
        except Exception as exc:  # noqa: BLE001
            self._failed(exc, "health")
            return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"[:300]}

    # ── collections ──
    def collection(self, model: str, dim: int) -> str:
        return f"{self.prefix}__{_slug(model)}__{int(dim)}"

    def ensure(self, model: str, dim: int) -> str:
        from qdrant_client import models as qm

        name = self.collection(model, dim)
        if name in self._known:
            return name
        with self._lock:
            client = self._get()
            if not client.collection_exists(name):
                client.create_collection(name, vectors_config=qm.VectorParams(size=int(dim), distance=qm.Distance.COSINE),
                                         on_disk_payload=True)
            for field in _KEYWORDS:
                client.create_payload_index(name, field, qm.PayloadSchemaType.KEYWORD, wait=True)
            for field in ("user_id", "record_id", "importance"):
                client.create_payload_index(name, field, qm.PayloadSchemaType.INTEGER, wait=True)
            client.create_payload_index(name, "updated_ts", qm.PayloadSchemaType.FLOAT, wait=True)
            self._known.add(name)
        return name

    def exists(self, model: str, dim: int) -> bool:
        name = self.collection(model, dim)
        if name in self._known:
            return True
        try:
            return bool(self._get().collection_exists(name))
        except Exception as exc:  # noqa: BLE001
            self._failed(exc, "exists")
            return False

    def drop(self, name: str) -> None:
        if not name.startswith(self.prefix + "__"):
            raise ValueError("refusing to drop a collection outside this prefix")
        self._get().delete_collection(name)
        self._known.discard(name)

    def list_collections(self) -> List[str]:
        return [c.name for c in self._get().get_collections().collections if c.name.startswith(self.prefix + "__")]

    # ── writes ──
    def upsert(self, model: str, dim: int, points: Sequence[Tuple[str, int, List[float], Dict[str, Any]]]) -> int:
        """``points``: ``(table, record_id, vector, payload)``. Raises on failure (the outbox retries)."""
        if not points:
            return 0
        from qdrant_client import models as qm

        name = self.ensure(model, dim)
        try:
            self._get().upsert(name, wait=True, points=[
                qm.PointStruct(id=point_id(t, rid), vector=vec, payload={**payload, "record_table": t, "record_id": int(rid)})
                for t, rid, vec, payload in points])
        except Exception as exc:  # noqa: BLE001
            self._failed(exc, "upsert")
            raise
        self.counters["upserted"] += len(points)
        return len(points)

    def _each_collection(self) -> List[str]:
        names = set(self._known)
        try:
            names.update(self.list_collections())
        except Exception as exc:  # noqa: BLE001
            self._failed(exc, "list")
            raise
        return sorted(names)

    def delete(self, items: Iterable[Tuple[str, int]]) -> int:
        """Remove points from every collection of this prefix (any model)."""
        from qdrant_client import models as qm

        ids = [point_id(t, rid) for t, rid in items]
        if not ids:
            return 0
        try:
            for name in self._each_collection():
                self._get().delete(name, points_selector=qm.PointIdsList(points=ids), wait=True)
        except Exception as exc:  # noqa: BLE001
            self._failed(exc, "delete")
            raise
        self.counters["deleted"] += len(ids)
        return len(ids)

    def purge_scope(self, scope: str) -> None:
        from qdrant_client import models as qm

        flt = qm.Filter(must=[qm.FieldCondition(key="scope", match=qm.MatchValue(value=scope))])
        try:
            for name in self._each_collection():
                self._get().delete(name, points_selector=qm.FilterSelector(filter=flt), wait=True)
        except Exception as exc:  # noqa: BLE001
            self._failed(exc, "purge_scope")
            raise

    # ── reads ──
    def search(self, model: str, dim: int, vector: List[float], *, scopes: Sequence[str], user_id: Optional[int],
               table: str, kinds: Optional[Sequence[str]] = None, layers: Optional[Sequence[str]] = None,
               limit: int = 40) -> Optional[List[Tuple[int, float]]]:
        """``[(record_id, score)]`` best first, or None when the index can't answer (caller falls back)."""
        if not (self.available and scopes):
            self.counters["fallbacks"] += 1
            return None
        from qdrant_client import models as qm

        must = [qm.FieldCondition(key="scope", match=qm.MatchAny(any=list(scopes))),
                qm.FieldCondition(key="record_table", match=qm.MatchValue(value=table))]
        if user_id is not None:
            must.append(qm.FieldCondition(key="user_id", match=qm.MatchValue(value=int(user_id))))
        if kinds:
            must.append(qm.FieldCondition(key="kind", match=qm.MatchAny(any=list(kinds))))
        if layers:
            must.append(qm.FieldCondition(key="layer", match=qm.MatchAny(any=list(layers))))
        try:
            if not self.exists(model, dim):
                self.counters["fallbacks"] += 1
                return None
            res = self._get().query_points(self.collection(model, dim), query=vector, query_filter=qm.Filter(must=must),
                                           limit=int(limit), with_payload=["record_id"])
        except Exception as exc:  # noqa: BLE001
            self._failed(exc, "search")
            self.counters["fallbacks"] += 1
            return None
        self.counters["searches"] += 1
        return [(int(p.payload["record_id"]), float(p.score)) for p in res.points]

    def scroll_ids(self, name: str, batch: int = 512):
        """Yield ``(table, record_id)`` of every point in a collection (reconciliation)."""
        offset = None
        while True:
            points, offset = self._get().scroll(name, limit=batch, offset=offset,
                                                with_payload=["record_table", "record_id"], with_vectors=False)
            for p in points:
                yield p.payload.get("record_table"), int(p.payload.get("record_id"))
            if offset is None:
                return

    def count(self, name: str) -> int:
        return int(self._get().count(name, exact=True).count)


_store: Optional[QdrantMemoryStore] = None
_slock = threading.Lock()


def store() -> QdrantMemoryStore:
    global _store
    with _slock:
        if _store is None:
            _store = QdrantMemoryStore()
        return _store


def reset(new: Optional[QdrantMemoryStore] = None) -> None:
    global _store
    with _slock:
        _store = new
