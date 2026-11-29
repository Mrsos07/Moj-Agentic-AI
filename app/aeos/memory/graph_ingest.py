"""Tracked Graphiti ingest: an episode is a durable row, not a fire-and-forget call.

PENDING (queued, possibly after a retry) → PROCESSING (leased by a worker) → COMPLETED (Graphiti confirmed the
extraction, or reported the body as a duplicate/empty) | FAILED (``GRAPH_INGEST_MAX_ATTEMPTS`` exhausted).
Accepting a request is never reported as success: ``status(id)`` tells the truth. While the graph is
unavailable nothing is claimed, so outages don't burn attempts; the episodes wait and land when it returns.
The worker binds the episode owner's principal, so the graph's ownership checks apply exactly as in a cycle.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from datetime import datetime, timedelta
from typing import Any, Dict, Optional, Union

from sqlalchemy import and_, func, or_

logger = logging.getLogger("aeos.memory.graph_ingest")

PENDING, PROCESSING, COMPLETED, FAILED = "PENDING", "PROCESSING", "COMPLETED", "FAILED"


def _int(name: str, default: int) -> int:
    try:
        return max(int(os.getenv(name, str(default))), 0)
    except ValueError:
        return default


def _session():
    from app.db.database import SessionLocal

    return SessionLocal()


def _model():
    from app.db.models import GraphIngest

    return GraphIngest


def submit(employee_id: str, payload: Union[str, Dict[str, Any]], *, name: str = "cycle",
           source_description: str = "aeos cognitive cycle", user_id: Optional[int] = None, db=None) -> int:
    """Queue an episode (inside ``db``'s transaction when given); returns its id. Same body twice ⇒ same id."""
    from app.aeos.security import gateway
    from app.aeos.security.data import clean

    gateway.owner(employee_id)
    if user_id is None:
        p = gateway.current.get()
        user_id = getattr(p, "user_id", None)
    body = json.dumps(clean(payload), ensure_ascii=False, sort_keys=True) if not isinstance(payload, str) \
        else clean(payload)
    digest = hashlib.sha256(body.encode("utf-8", "ignore")).hexdigest()
    G = _model()
    own = db is None
    db = db or _session()
    try:
        existing = db.query(G.id).filter(G.employee_id == employee_id, G.digest == digest).first()
        if existing:
            return existing[0]
        now = datetime.utcnow()
        row = G(employee_id=employee_id, user_id=user_id, name=name[:200], source_description=source_description,
                payload=body, digest=digest, status=PENDING, available_at=now, created_at=now, updated_at=now)
        db.add(row)
        db.flush()
        rid = row.id
        if own:
            db.commit()
        return rid
    finally:
        if own:
            db.close()


def status(ingest_id: int) -> Optional[Dict[str, Any]]:
    G = _model()
    with _session() as db:
        r = db.get(G, int(ingest_id))
        if r is None:
            return None
        return {"id": r.id, "employee_id": r.employee_id, "status": r.status, "outcome": r.outcome,
                "attempts": r.attempts, "last_error": r.last_error,
                "completed_at": r.completed_at.isoformat(timespec="seconds") if r.completed_at else None}


def counts(employee_id: Optional[str] = None) -> Dict[str, int]:
    G = _model()
    with _session() as db:
        q = db.query(G.status, func.count(G.id))
        if employee_id:
            q = q.filter(G.employee_id == employee_id)
        return {s: n for s, n in q.group_by(G.status)}


def retry_failed(employee_id: Optional[str] = None) -> int:
    G = _model()
    with _session() as db:
        q = db.query(G).filter(G.status == FAILED)
        if employee_id:
            q = q.filter(G.employee_id == employee_id)
        n = q.update({G.status: PENDING, G.attempts: 0, G.available_at: datetime.utcnow(), G.last_error: None},
                     synchronize_session=False)
        db.commit()
        return n


class GraphIngestWorker:
    def __init__(self, graph=None, lease_s: Optional[int] = None) -> None:
        self._graph = graph
        self.max_attempts = max(_int("GRAPH_INGEST_MAX_ATTEMPTS", 6), 1)
        self.timeout = float(_int("GRAPH_INGEST_TIMEOUT_SECONDS", 240) or 240)
        self.lease_s = lease_s or int(self.timeout + 120)
        self.poll_s = max(_int("GRAPH_INGEST_POLL_SECONDS", 5), 1)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.counters: Dict[str, int] = {"completed": 0, "retried": 0, "failed": 0, "skipped_unavailable": 0}

    @property
    def graph(self):
        if self._graph is None:
            from .graphiti_store import get_graphiti_store

            self._graph = get_graphiti_store()
        return self._graph

    def _claim(self, db):
        G = _model()
        now = datetime.utcnow()
        q = (db.query(G).filter(or_(and_(G.status == PENDING, G.available_at <= now),
                                    and_(G.status == PROCESSING, G.lease_until < now)))
             .order_by(G.id).limit(1))
        if db.get_bind().dialect.name == "postgresql":
            q = q.with_for_update(skip_locked=True)
        row = q.first()
        if row is None:
            db.commit()
            return None
        row.status, row.lease_until, row.updated_at = PROCESSING, now + timedelta(seconds=self.lease_s), now
        claim = {"id": row.id, "employee_id": row.employee_id, "user_id": row.user_id, "name": row.name,
                 "source_description": row.source_description, "payload": row.payload, "attempts": row.attempts}
        db.commit()
        return claim

    def _finish(self, db, claim, *, outcome: Optional[str] = None, error: Optional[str] = None,
                release: bool = False) -> None:
        G = _model()
        now = datetime.utcnow()
        q = db.query(G).filter(G.id == claim["id"], G.status == PROCESSING)
        if release:
            q.update({G.status: PENDING, G.lease_until: None, G.updated_at: now}, synchronize_session=False)
        elif error is None:
            q.update({G.status: COMPLETED, G.outcome: outcome, G.lease_until: None, G.last_error: None,
                      G.completed_at: now, G.updated_at: now}, synchronize_session=False)
            self.counters["completed"] += 1
        else:
            attempts = claim["attempts"] + 1
            failed = attempts >= self.max_attempts
            q.update({G.status: FAILED if failed else PENDING, G.attempts: attempts, G.lease_until: None,
                      G.last_error: error[:1000], G.updated_at: now,
                      G.available_at: now + timedelta(seconds=min(30 * 2 ** claim["attempts"], 6 * 3600))},
                     synchronize_session=False)
            self.counters["failed" if failed else "retried"] += 1
        db.commit()

    def run_once(self) -> Optional[str]:
        """Process at most one episode; returns its final state for this attempt (or None if idle)."""
        from app.aeos.security import gateway

        graph = self.graph
        if graph is None or not hasattr(graph, "ingest_sync"):
            return None
        db = _session()
        try:
            claim = self._claim(db)
            if claim is None:
                return None
            if claim["user_id"] is None:
                self._finish(db, claim, error="episode has no owner")
                return FAILED
            try:
                payload = json.loads(claim["payload"])
            except ValueError:
                payload = claim["payload"]
            try:
                token = gateway.current.set(None)
                try:
                    with gateway.execution(claim["user_id"], claim["employee_id"]):
                        res = graph.ingest_sync(claim["employee_id"], payload, name=claim["name"],
                                                source_description=claim["source_description"] or "aeos cognitive cycle",
                                                timeout=self.timeout) or {}
                finally:
                    gateway.current.reset(token)
            except Exception as exc:  # noqa: BLE001 - extraction/LLM/driver failures are retried
                logger.warning("graph ingest %s failed: %s", claim["id"], exc)
                self._finish(db, claim, error=f"{type(exc).__name__}: {exc}")
                return PENDING
            state = res.get("status")
            if state == "unavailable":
                self.counters["skipped_unavailable"] += 1
                self._finish(db, claim, release=True)
                return "unavailable"
            if state in ("completed", "duplicate", "empty"):
                self._finish(db, claim, outcome=state)
                return COMPLETED
            self._finish(db, claim, error=f"unexpected graph reply: {res!r}"[:300])
            return PENDING
        finally:
            db.close()

    def _loop(self) -> None:
        logger.info("graph ingest worker started")
        while not self._stop.is_set():
            try:
                state = self.run_once()
            except Exception:  # noqa: BLE001
                logger.exception("graph ingest loop error")
                state = None
            if state in (None, "unavailable"):
                self._stop.wait(self.poll_s if state is None else 60)
        logger.info("graph ingest worker stopped")

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="AEOSGraphIngest")
        self._thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout)


_worker: Optional[GraphIngestWorker] = None


def start(graph=None) -> Optional[GraphIngestWorker]:
    global _worker
    if os.getenv("GRAPH_INGEST_WORKER", "1").strip().lower() in ("0", "false", "no"):
        return None
    _worker = _worker or GraphIngestWorker(graph)
    _worker.start()
    return _worker


def stop() -> None:
    if _worker is not None:
        _worker.stop()
