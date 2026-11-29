"""Memory → Qdrant synchronization: transactional outbox, idempotent indexer, DLQ, backfill, reconciliation.

- ``enqueue`` is called inside the same DB transaction that changes a memory row, so the row and its outbox
  entry commit (or roll back) together. Entries coalesce per item (``item_key`` is unique) and every enqueue
  bumps ``seq``; the indexer marks an entry COMPLETED only if ``seq`` is unchanged, so a newer change made while
  it was working is never lost.
- Point IDs are stable and upserts idempotent: replaying an entry is harmless.
- Failures back off exponentially; after ``MEMORY_INDEX_MAX_ATTEMPTS`` the entry is DEAD (DLQ). While Qdrant or
  the embedding provider is unavailable nothing is claimed, so outages don't burn attempts.
- ``reconcile`` compares PostgreSQL with the active collection and repairs both directions.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import and_, or_

from . import provenance as P

logger = logging.getLogger("aeos.memory.indexer")

AGENT_KINDS = ("preference", "instruction", "fact", "decision", "person", "lesson", "event")
LAYERS = ("semantic", "long_term")
PENDING, PROCESSING, COMPLETED, DEAD = "PENDING", "PROCESSING", "COMPLETED", "DEAD"


def _int(name: str, default: int) -> int:
    try:
        return max(int(os.getenv(name, str(default))), 0)
    except ValueError:
        return default


def _session():
    from app.db.database import SessionLocal

    return SessionLocal()


def _models():
    from app.db.models import AgentMemory, EmployeeMemoryRecord, MemoryIndexState, MemoryOutbox

    return AgentMemory, EmployeeMemoryRecord, MemoryOutbox, MemoryIndexState


# ─────────────────────────── outbox writes ───────────────────────────
def enqueue(db, table: str, record_id: int, op: str = "upsert") -> None:
    _enqueue(db, f"{table}:{int(record_id)}", op, record_table=table, record_id=int(record_id))


def enqueue_scope_purge(db, scope: str) -> None:
    _enqueue(db, f"scope:{scope}", "purge_scope", scope=scope)


def enqueue_many(db, table: str, ids: Iterable[int], op: str) -> int:
    n = 0
    for rid in ids:
        enqueue(db, table, rid, op)
        n += 1
    return n


def _enqueue(db, key: str, op: str, **fields) -> None:
    _, _, O, _ = _models()
    t = O.__table__
    now = datetime.utcnow()
    if db.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    stmt = insert(t).values(item_key=key, op=op, status=PENDING, seq=1, attempts=0, available_at=now,
                            created_at=now, updated_at=now, **fields)
    db.execute(stmt.on_conflict_do_update(index_elements=["item_key"], set_={
        "op": op, "status": PENDING, "seq": t.c.seq + 1, "attempts": 0, "available_at": now,
        "lease_until": None, "last_error": None, "updated_at": now}))


# ─────────────────────────── payloads ───────────────────────────
class _Owners:
    """employee_id → user_id and conversation → user_id, cached per batch."""

    def __init__(self, db) -> None:
        self.db, self._emp, self._conv = db, {}, {}

    def employee(self, eid: str) -> Optional[int]:
        if eid not in self._emp:
            from app.db.models import AIEmployee

            row = self.db.get(AIEmployee, eid)
            self._emp[eid] = row.user_id if row else None
        return self._emp[eid]

    def scope_user(self, scope: str) -> Optional[int]:
        kind, _, ident = scope.partition(":")
        if kind == "coordinator" and ident.isdigit():
            return int(ident)
        if kind == "employee":
            return self.employee(ident)
        return None


def eligible(table: str, row) -> bool:
    if row is None or row.status != P.ACTIVE or (row.expires_at and row.expires_at <= datetime.utcnow()):
        return False
    if not (row.content or "").strip():
        return False
    return row.kind in AGENT_KINDS if table == "agent" else row.layer in LAYERS


def payload(table: str, row, owners: _Owners) -> Dict[str, Any]:
    stamp = (row.updated_at or row.created_at or datetime.utcnow()).timestamp()
    if table == "agent":
        kind_, _, ident = row.scope.partition(":")
        return {"scope": row.scope, "user_id": owners.scope_user(row.scope),
                "employee_id": ident if kind_ == "employee" else None, "kind": row.kind,
                "trust_level": row.trust_level, "source_type": row.source_type,
                "importance": int(row.importance or 1), "updated_ts": stamp}
    return {"scope": f"employee:{row.employee_id}", "user_id": owners.employee(row.employee_id),
            "employee_id": row.employee_id, "kind": row.layer, "layer": row.layer,
            "trust_level": row.trust_level, "source_type": row.source_type,
            "importance": int(row.importance or 1), "updated_ts": stamp}


# ─────────────────────────── worker ───────────────────────────
class MemoryIndexer:
    def __init__(self, batch: Optional[int] = None, lease_s: int = 120) -> None:
        self.batch = batch or max(_int("MEMORY_INDEX_BATCH", 64), 1)
        self.lease_s = lease_s
        self.max_attempts = max(_int("MEMORY_INDEX_MAX_ATTEMPTS", 8), 1)
        self.poll_s = max(_int("MEMORY_INDEX_POLL_SECONDS", 2), 1)
        self.reconcile_every = _int("MEMORY_RECONCILE_SECONDS", 6 * 3600)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_reconcile = time.monotonic()
        self.counters: Dict[str, int] = {"completed": 0, "retried": 0, "dead": 0, "skipped_unavailable": 0}

    # ── claiming ──
    def _claim(self, db) -> List[Any]:
        _, _, O, _ = _models()
        now = datetime.utcnow()
        q = (db.query(O).filter(or_(and_(O.status == PENDING, O.available_at <= now),
                                    and_(O.status == PROCESSING, O.lease_until < now)))
             .order_by(O.id).limit(self.batch))
        if db.get_bind().dialect.name == "postgresql":
            q = q.with_for_update(skip_locked=True)
        rows = q.all()
        for r in rows:
            r.status, r.lease_until = PROCESSING, now + timedelta(seconds=self.lease_s)
        claimed = [(r.id, r.seq, r.op, r.record_table, r.record_id, r.scope, r.attempts) for r in rows]
        db.commit()
        return claimed

    def _finish(self, db, entry, error: Optional[str] = None) -> None:
        _, _, O, _ = _models()
        oid, seq, attempts = entry[0], entry[1], entry[6]
        q = db.query(O).filter(O.id == oid, O.seq == seq, O.status == PROCESSING)
        if error is None:
            n = q.update({O.status: COMPLETED, O.lease_until: None, O.last_error: None,
                          O.updated_at: datetime.utcnow()}, synchronize_session=False)
            self.counters["completed"] += n
            return
        dead = attempts + 1 >= self.max_attempts
        q.update({O.status: DEAD if dead else PENDING, O.attempts: attempts + 1, O.lease_until: None,
                  O.last_error: error[:1000], O.updated_at: datetime.utcnow(),
                  O.available_at: datetime.utcnow() + timedelta(seconds=min(5 * 2 ** attempts, 3600))},
                 synchronize_session=False)
        self.counters["dead" if dead else "retried"] += 1

    def _release(self, db, claimed) -> None:
        _, _, O, _ = _models()
        db.query(O).filter(O.id.in_([c[0] for c in claimed]), O.status == PROCESSING).update(
            {O.status: PENDING, O.lease_until: None}, synchronize_session=False)
        db.commit()

    # ── processing ──
    def _vectors(self, db, table: str, rows: List[Any]):
        """Reuse stored embeddings of the current model; embed the rest and store them back on the row."""
        from .embeddings import pipeline

        M = _models()[0 if table == "agent" else 1]
        pipe = pipeline()
        model = pipe.current_model()
        need = [r for r in rows if not (r.embedding and r.embedding_model == model)]
        if need:
            emb = pipe.embed([r.content for r in need])
            if emb is None:
                raise RuntimeError("embedding provider unavailable")
            for r, v in zip(need, emb.vectors):
                db.query(M).filter(M.id == r.id).update(
                    {M.embedding: json.dumps(v), M.embedding_model: emb.model, M.updated_at: r.updated_at},
                    synchronize_session=False)
                r.embedding, r.embedding_model = json.dumps(v), emb.model
        out, dim = [], None
        for r in rows:
            v = json.loads(r.embedding)
            if dim is None:
                dim = len(v)
            if len(v) != dim:
                raise RuntimeError(f"stored embedding of {table}:{r.id} has dimension {len(v)} not {dim}")
            out.append((r, v))
        return model, dim, out

    def run_once(self) -> Dict[str, int]:
        from .embeddings import pipeline
        from .vector_store import store

        st = store()
        if not st.available or pipeline().current_model() is None:
            self.counters["skipped_unavailable"] += 1
            return {"claimed": 0}
        db = _session()
        try:
            claimed = self._claim(db)
            if not claimed:
                return {"claimed": 0}
            if not st.available:
                self._release(db, claimed)
                return {"claimed": 0}
            owners = _Owners(db)
            groups: Dict[Tuple[str, str], List[Any]] = {}
            for entry in claimed:
                groups.setdefault((entry[2], entry[3] or ""), []).append(entry)
            for (op, table), entries in groups.items():
                try:
                    self._apply(db, st, op, table, entries, owners)
                    for e in entries:
                        self._finish(db, e)
                except Exception as exc:  # noqa: BLE001
                    db.rollback()
                    logger.warning("memory index %s/%s failed: %s", op, table, exc)
                    for e in entries:
                        self._finish(db, e, f"{type(exc).__name__}: {exc}")
                db.commit()
            return {"claimed": len(claimed)}
        finally:
            db.close()

    def _apply(self, db, st, op: str, table: str, entries, owners: _Owners) -> None:
        if op == "purge_scope":
            for e in entries:
                st.purge_scope(e[5])
            return
        if op == "delete":
            st.delete([(table, e[4]) for e in entries])
            return
        M = _models()[0 if table == "agent" else 1]
        rows = {r.id: r for r in db.query(M).filter(M.id.in_([e[4] for e in entries]))}
        live = [rows[e[4]] for e in entries if eligible(table, rows.get(e[4]))]
        gone = [(table, e[4]) for e in entries if not eligible(table, rows.get(e[4]))]
        if gone:
            st.delete(gone)
        if live:
            model, dim, vecs = self._vectors(db, table, live)
            st.upsert(model, dim, [(table, r.id, v, payload(table, r, owners)) for r, v in vecs])
            _state_touch(db, st.collection(model, dim), model, dim)

    # ── thread ──
    def _loop(self) -> None:
        logger.info("memory indexer started")
        while not self._stop.is_set():
            try:
                done = self.run_once().get("claimed", 0)
                if self.reconcile_every and time.monotonic() - self._last_reconcile >= self.reconcile_every:
                    self._last_reconcile = time.monotonic()
                    logger.info("memory reconcile: %s", reconcile())
            except Exception:  # noqa: BLE001
                logger.exception("memory indexer loop error")
                done = 0
            if not done:
                self._stop.wait(self.poll_s)
        logger.info("memory indexer stopped")

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="AEOSMemoryIndexer")
        self._thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout)

    def drain(self, max_rounds: int = 1000) -> int:
        """Process until nothing is claimable (backfill script and tests)."""
        total = 0
        for _ in range(max_rounds):
            n = self.run_once().get("claimed", 0)
            total += n
            if not n:
                break
        return total


def _state_touch(db, name: str, model: str, dim: int) -> None:
    _, _, _, S = _models()
    now = datetime.utcnow()
    row = db.get(S, name)
    if row is None:
        db.add(S(name=name, model=model, dim=dim, status="BUILDING", started_at=now, updated_at=now))
    else:
        row.updated_at = now


# ─────────────────────────── backfill / verify / reconcile ───────────────────────────
def _eligible_query(db, table: str):
    A, L, _, _ = _models()
    M = A if table == "agent" else L
    q = db.query(M.id).filter(P.active(M), M.content != "")
    return M, q.filter(M.kind.in_(AGENT_KINDS)) if table == "agent" else q.filter(M.layer.in_(LAYERS))


def current_collection() -> Optional[Tuple[str, str, int]]:
    """``(name, model, dim)`` for the current embedding model, probing the provider once if needed."""
    from .embeddings import pipeline
    from .vector_store import store

    pipe = pipeline()
    model = pipe.current_model()
    if model is None:
        return None
    dim = pipe.dim_of(model)
    if dim is None:
        probe = pipe.embed_one("dimension probe")
        if probe is None:
            return None
        dim = probe.dim
    return store().collection(model, dim), model, dim


def backfill(batch: int = 500, limit: Optional[int] = None, progress=None) -> Dict[str, Any]:
    """Enqueue every eligible row after the saved cursor (resumable); the indexer embeds and upserts them."""
    _, _, _, S = _models()
    cur = current_collection()
    if cur is None:
        raise RuntimeError("no embedding provider: configure OPENROUTER_API_KEY (or OPENAI_API_KEY) first")
    name, model, dim = cur
    db = _session()
    try:
        state = db.get(S, name) or S(name=name, model=model, dim=dim, status="BUILDING", started_at=datetime.utcnow())
        db.add(state)
        db.commit()
        enqueued = 0
        for table, attr in (("agent", "cursor_agent"), ("layer", "cursor_layer")):
            M, q = _eligible_query(db, table)
            while limit is None or enqueued < limit:
                cursor = getattr(state, attr) or 0
                ids = [r[0] for r in q.filter(M.id > cursor).order_by(M.id).limit(batch)]
                if not ids:
                    break
                enqueue_many(db, table, ids, "upsert")
                setattr(state, attr, ids[-1])
                state.enqueued = (state.enqueued or 0) + len(ids)
                state.updated_at = datetime.utcnow()
                db.commit()
                enqueued += len(ids)
                if progress:
                    progress(table, ids[-1], state.enqueued)
        return {"collection": name, "model": model, "dim": dim, "enqueued_now": enqueued,
                "enqueued_total": state.enqueued, "cursor_agent": state.cursor_agent,
                "cursor_layer": state.cursor_layer}
    finally:
        db.close()


def outbox_counts(db=None) -> Dict[str, int]:
    _, _, O, _ = _models()
    own = db is None
    db = db or _session()
    try:
        from sqlalchemy import func

        return {s: n for s, n in db.query(O.status, func.count(O.id)).group_by(O.status)}
    finally:
        if own:
            db.close()


def reconcile(fix: bool = True) -> Dict[str, Any]:
    """PostgreSQL ⇄ Qdrant: missing points are enqueued, stale points deleted. Marks the collection READY
    when they match and the outbox has nothing pending or dead."""
    from .vector_store import store

    _, _, _, S = _models()
    cur = current_collection()
    st = store()
    if cur is None or not st.available:
        return {"ok": False, "reason": "embedding provider or Qdrant unavailable"}
    name, model, dim = cur
    db = _session()
    try:
        expected = set()
        for table in ("agent", "layer"):
            _, q = _eligible_query(db, table)
            expected.update((table, r[0]) for r in q)
        indexed = set(st.scroll_ids(name)) if st.exists(model, dim) else set()
        missing, stale = expected - indexed, indexed - expected
        if fix:
            for table, rid in missing:
                enqueue(db, table, rid, "upsert")
            if stale:
                st.delete(list(stale))
            db.commit()
        counts = outbox_counts(db)
        ready = not missing and not stale and not counts.get(PENDING) and not counts.get(DEAD) \
            and not counts.get(PROCESSING)
        state = db.get(S, name)
        if state is not None:
            state.verified_at = datetime.utcnow()
            if ready:
                state.status, state.finished_at = "READY", state.finished_at or datetime.utcnow()
            db.commit()
        return {"ok": True, "collection": name, "expected": len(expected), "indexed": len(indexed),
                "missing": len(missing), "stale": len(stale), "outbox": counts, "ready": ready}
    finally:
        db.close()


def retry_dead(db=None) -> int:
    _, _, O, _ = _models()
    own = db is None
    db = db or _session()
    try:
        n = db.query(O).filter(O.status == DEAD).update(
            {O.status: PENDING, O.attempts: 0, O.available_at: datetime.utcnow()}, synchronize_session=False)
        db.commit()
        return n
    finally:
        if own:
            db.close()


_indexer: Optional[MemoryIndexer] = None


def start() -> Optional[MemoryIndexer]:
    global _indexer
    if os.getenv("MEMORY_INDEXER", "1").strip().lower() in ("0", "false", "no"):
        return None
    _indexer = _indexer or MemoryIndexer()
    _indexer.start()
    return _indexer


def stop() -> None:
    if _indexer is not None:
        _indexer.stop()
