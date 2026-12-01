"""Business state shared by every process (API replicas, workers, scheduler) — PostgreSQL, not process memory.

A namespaced key/value store with TTL for state that must survive a restart or be visible to another process:
pending X confirmations, the campaign plan awaiting the owner's approval, clone-job progress, media pools,
consumed internal-callback nonces. Pure caches (search results, embeddings) stay per-process on purpose.

``pop`` is atomic (``DELETE … RETURNING``), so a confirmation is taken by exactly one request; ``add_once``
inserts or fails, so a nonce is consumed once across replicas.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import delete, or_, select
from sqlalchemy.exc import IntegrityError

logger = logging.getLogger("app.shared_state")


def _session():
    from app.db.database import SessionLocal

    return SessionLocal()


def _model():
    from app.db.models import SharedState

    return SharedState


def _id(namespace: str, key: str) -> str:
    return f"{namespace}|{key}"[:250]


def _live(M, now: datetime):
    return or_(M.expires_at.is_(None), M.expires_at > now)


def _expiry(ttl: Optional[float]) -> Optional[datetime]:
    return datetime.utcnow() + timedelta(seconds=float(ttl)) if ttl else None


def put(namespace: str, key: str, value: Any, ttl: Optional[float] = None, user_id: Optional[int] = None) -> None:
    M = _model()
    data = json.dumps(value, ensure_ascii=False, default=str)
    with _session() as db:
        row = db.get(M, _id(namespace, key))
        if row is None:
            db.add(M(id=_id(namespace, key), namespace=namespace, key=str(key), user_id=user_id, value=data, expires_at=_expiry(ttl),
                     updated_at=datetime.utcnow()))
        else:
            row.value, row.expires_at, row.user_id, row.updated_at = data, _expiry(ttl), user_id, datetime.utcnow()
        try:
            db.commit()
        except IntegrityError:  # a concurrent first write of the same key: last writer wins
            db.rollback()
            db.query(M).filter(M.namespace == namespace, M.key == str(key)).update(
                {M.value: data, M.expires_at: _expiry(ttl), M.user_id: user_id, M.updated_at: datetime.utcnow()})
            db.commit()


def get(namespace: str, key: str, default: Any = None) -> Any:
    M = _model()
    with _session() as db:
        row = db.execute(select(M.value).where(M.namespace == namespace, M.key == str(key),
                                               _live(M, datetime.utcnow()))).first()
    return json.loads(row[0]) if row else default


def pop(namespace: str, key: str, default: Any = None) -> Any:
    """Atomically take the value (one taker wins, even across replicas)."""
    M = _model()
    with _session() as db:
        stmt = delete(M).where(M.namespace == namespace, M.key == str(key), _live(M, datetime.utcnow()))
        if db.get_bind().dialect.name == "postgresql":
            row = db.execute(stmt.returning(M.value)).first()
        else:
            row = db.execute(select(M.value).where(M.namespace == namespace, M.key == str(key),
                                                   _live(M, datetime.utcnow()))).first()
            db.execute(stmt)
        db.commit()
    return json.loads(row[0]) if row else default


def delete_key(namespace: str, key: str) -> None:
    M = _model()
    with _session() as db:
        db.execute(delete(M).where(M.namespace == namespace, M.key == str(key)))
        db.commit()


def items(namespace: str, user_id: Optional[int] = None) -> List[Tuple[str, Any]]:
    M = _model()
    with _session() as db:
        q = select(M.key, M.value).where(M.namespace == namespace, _live(M, datetime.utcnow()))
        if user_id is not None:
            q = q.where(M.user_id == user_id)
        return [(k, json.loads(v)) for k, v in db.execute(q.order_by(M.updated_at))]


def delete_where(namespace: str, user_id: Optional[int] = None, keys: Optional[List[str]] = None) -> int:
    M = _model()
    with _session() as db:
        stmt = delete(M).where(M.namespace == namespace)
        if user_id is not None:
            stmt = stmt.where(M.user_id == user_id)
        if keys is not None:
            stmt = stmt.where(M.key.in_([str(k) for k in keys] or [""]))
        n = db.execute(stmt).rowcount or 0
        db.commit()
        return n


def add_once(namespace: str, key: str, ttl: Optional[float] = None, value: Any = True) -> bool:
    """Insert if absent (or expired); False if a live entry exists — a cross-replica "first use only"."""
    M = _model()
    now = datetime.utcnow()
    with _session() as db:
        db.execute(delete(M).where(M.namespace == namespace, M.key == str(key), M.expires_at.isnot(None),
                                   M.expires_at <= now))
        db.add(M(id=_id(namespace, key), namespace=namespace, key=str(key), value=json.dumps(value, default=str), expires_at=_expiry(ttl),
                 updated_at=now))
        try:
            db.commit()
            return True
        except IntegrityError:
            db.rollback()
            return False


def purge_expired() -> int:
    M = _model()
    with _session() as db:
        n = db.execute(delete(M).where(M.expires_at.isnot(None), M.expires_at <= datetime.utcnow())).rowcount or 0
        db.commit()
        return n


def update(namespace: str, key: str, fn, ttl: Optional[float] = None, user_id: Optional[int] = None,
           default: Any = None) -> Any:
    """Read-modify-write under a row lock (PostgreSQL), for progress records updated by a background thread."""
    M = _model()
    with _session() as db:
        q = db.query(M).filter(M.namespace == namespace, M.key == str(key))
        if db.get_bind().dialect.name == "postgresql":
            q = q.with_for_update()
        row = q.first()
        current = json.loads(row.value) if row is not None else default
        new = fn(current)
        data = json.dumps(new, ensure_ascii=False, default=str)
        if row is None:
            db.add(M(id=_id(namespace, key), namespace=namespace, key=str(key), user_id=user_id, value=data,
                     expires_at=_expiry(ttl), updated_at=datetime.utcnow()))
        else:
            row.value, row.updated_at = data, datetime.utcnow()
            if ttl:
                row.expires_at = _expiry(ttl)
        db.commit()
        return new


def snapshot(namespace: str) -> Dict[str, Any]:
    return dict(items(namespace))
