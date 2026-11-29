"""
Concrete memory layers.

- ``WorkingMemory`` is in-process and ephemeral (lives only for the runtime).
- The persistent layers share a SQL-backed store (``EmployeeMemoryRecord``),
  differing only in their ``layer_type`` and recall strategy.
- ``SemanticMemory`` supports lightweight lexical ranking now and can be upgraded
  to vector search later without changing the interface.
"""
from __future__ import annotations

import json
import threading
from collections import defaultdict
from datetime import datetime
from typing import Dict, List

from app.db.database import SessionLocal
from app.db.models import EmployeeMemoryRecord

from . import provenance as P
from .base import IMemoryLayer, MemoryLayerType, MemoryRecord
from .indexer import LAYERS as INDEXED_LAYERS, enqueue, enqueue_many


class WorkingMemory(IMemoryLayer):
    """Ephemeral scratchpad shared within a single runtime (per-process)."""

    layer_type = MemoryLayerType.WORKING

    def __init__(self) -> None:
        self._store: Dict[str, List[MemoryRecord]] = defaultdict(list)
        self._lock = threading.RLock()

    def store(self, employee_id: str, record: MemoryRecord) -> None:
        with self._lock:
            self._store[employee_id].append(record)

    def recall(self, employee_id: str, query: str = "", limit: int = 10) -> List[MemoryRecord]:
        with self._lock:
            items = list(self._store.get(employee_id, ()))
        return items[-limit:]

    def clear(self, employee_id: str) -> None:
        with self._lock:
            self._store.pop(employee_id, None)


class _SqlMemoryLayer(IMemoryLayer):
    """Base for persistent layers backed by EmployeeMemoryRecord."""

    layer_type: MemoryLayerType

    def __init__(self, session_factory=SessionLocal) -> None:
        self._session_factory = session_factory

    def store(self, employee_id: str, record: MemoryRecord) -> None:
        source, trust, confidence = P.classify(record.source)
        quarantine = P.suspicious(record.content, trust)
        db = self._session_factory()
        try:
            row = EmployeeMemoryRecord(
                employee_id=employee_id,
                layer=self.layer_type.value,
                key=record.key,
                content=record.content,
                importance=min(record.importance, 3) if trust == "external" else record.importance,
                extra_metadata=json.dumps(record.metadata, ensure_ascii=False),
                source_type=source, trust_level=trust, confidence=confidence,
                expires_at=P.expires_at(trust),
                status=P.QUARANTINED if quarantine else P.ACTIVE, status_reason=quarantine,
            )
            db.add(row)
            if self.layer_type.value in INDEXED_LAYERS:
                db.flush()
                enqueue(db, "layer", row.id)
            db.commit()
        finally:
            db.close()

    def _row_to_record(self, row: EmployeeMemoryRecord) -> MemoryRecord:
        meta = {}
        try:
            meta = json.loads(row.extra_metadata) if row.extra_metadata else {}
        except Exception:  # noqa: BLE001
            meta = {}
        return MemoryRecord(
            layer=self.layer_type,
            content=row.content,
            key=row.key,
            importance=row.importance or 1,
            metadata=meta,
            created_at=row.created_at or datetime.utcnow(),
            source=row.source_type,
            trust_level=row.trust_level,
        )

    def _live(self, db, employee_id: str):
        return (db.query(EmployeeMemoryRecord)
                .filter(EmployeeMemoryRecord.employee_id == employee_id)
                .filter(EmployeeMemoryRecord.layer == self.layer_type.value)
                .filter(P.active(EmployeeMemoryRecord)))

    @staticmethod
    def _touch(db, rows) -> None:
        if rows:
            db.query(EmployeeMemoryRecord).filter(EmployeeMemoryRecord.id.in_([r.id for r in rows])).update(
                {EmployeeMemoryRecord.last_used_at: datetime.utcnow()}, synchronize_session=False)
            db.commit()

    def recall(self, employee_id: str, query: str = "", limit: int = 10) -> List[MemoryRecord]:
        db = self._session_factory()
        try:
            q = self._live(db, employee_id)
            if query:
                # ilike: LIKE في SQLite غير حساس لحالة الأحرف وفي PostgreSQL حساس — نُبقي سلوك SQLite
                q = q.filter(EmployeeMemoryRecord.content.ilike(f"%{query}%"))
            rows = q.order_by(EmployeeMemoryRecord.created_at.desc()).limit(limit).all()
            records = [self._row_to_record(r) for r in rows]
            self._touch(db, rows)
            return records
        finally:
            db.close()

    def clear(self, employee_id: str) -> None:
        db = self._session_factory()
        try:
            q = db.query(EmployeeMemoryRecord).filter(
                EmployeeMemoryRecord.employee_id == employee_id,
                EmployeeMemoryRecord.layer == self.layer_type.value,
            )
            if self.layer_type.value in INDEXED_LAYERS:
                enqueue_many(db, "layer", [r[0] for r in q.with_entities(EmployeeMemoryRecord.id)], "delete")
            q.delete()
            db.commit()
        finally:
            db.close()


class ConversationMemory(_SqlMemoryLayer):
    layer_type = MemoryLayerType.CONVERSATION


class LongTermMemory(_SqlMemoryLayer):
    layer_type = MemoryLayerType.LONG_TERM


class ReflectionMemory(_SqlMemoryLayer):
    layer_type = MemoryLayerType.REFLECTION


class SemanticMemory(_SqlMemoryLayer):
    """Knowledge retrieval with a lightweight lexical relevance ranking.

    Upgradeable to vector similarity by populating the ``embedding`` column and
    overriding :meth:`recall` — the interface stays the same.
    """

    layer_type = MemoryLayerType.SEMANTIC

    def recall(self, employee_id: str, query: str = "", limit: int = 10) -> List[MemoryRecord]:
        if query.strip():
            from . import retrieval

            db = self._session_factory()
            try:
                hits = retrieval.search(db, EmployeeMemoryRecord, table="layer", scopes=[f"employee:{employee_id}"],
                                        query=query, k=limit, layers=[self.layer_type.value], min_relevance=0.15)
                rows = [r for r, _, _ in hits]
                records = [self._row_to_record(r) for r in rows]
                self._touch(db, rows)
                if records:
                    return records
            finally:
                db.close()
        db = self._session_factory()
        try:
            rows = (
                self._live(db, employee_id)
                .order_by(EmployeeMemoryRecord.created_at.desc())
                .limit(200)
                .all()
            )
            records = [self._row_to_record(r) for r in rows]
            terms = {t for t in query.lower().split() if len(t) > 2} if query else set()

            def score(rec: MemoryRecord) -> float:
                text = rec.content.lower()
                hits = sum(text.count(t) for t in terms)
                return hits + rec.importance * 0.5

            if terms:
                picked = [i for i in sorted(range(len(records)), key=lambda i: score(records[i]), reverse=True)
                          if score(records[i]) > 0][:limit]
            else:
                picked = list(range(min(limit, len(records))))
            self._touch(db, [rows[i] for i in picked])
            return [records[i] for i in picked]
        finally:
            db.close()
