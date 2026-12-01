"""Cross-process realtime delivery over PostgreSQL LISTEN/NOTIFY.

Producers (workers, the scheduler, any API replica) call ``publish``: the message is stored in
``realtime_outbox`` (replayable types, and anything too large for a NOTIFY payload) and announced on the
``moj_realtime`` channel with its ``seq``; small ephemeral messages (typing, task_update) travel inline.
Every API replica runs a ``Listener`` that delivers announcements to the WebSocket connections it holds.

No message is lost to a listener outage: replayable messages are in the outbox, and after a reconnect the
listener calls ``on_gap`` so connected users are resynced from their last seen ``seq`` (the browser also asks
for everything after its last seq when it reconnects).
"""
from __future__ import annotations

import collections
import json
import logging
import select
import threading
import time
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("app.realtime_notify")

CHANNEL = "moj_realtime"
_INLINE_LIMIT = 7000          # PostgreSQL caps a NOTIFY payload at 8000 bytes
_listeners: List["Listener"] = []


def publish(user_id: Optional[int], payload: Dict[str, Any]) -> None:
    from sqlalchemy import text

    from app.db import database
    from app.services import task_checkpoints as TC

    if user_id is None:
        return
    stored = TC.outbox_record(user_id, payload)
    if "seq" in stored:
        note = {"u": int(user_id), "seq": stored["seq"], "t": round(time.time(), 3)}
    else:
        note = {"u": int(user_id), "p": payload, "t": round(time.time(), 3)}
        if len(json.dumps(note, ensure_ascii=False, default=str).encode("utf-8")) > _INLINE_LIMIT:
            stored = TC.outbox_record(user_id, payload, force=True)
            note = ({"u": int(user_id), "seq": stored.get("seq"), "t": round(time.time(), 3)}
                    if "seq" in stored else None)
    if note is None:
        return
    with database.engine.connect() as c:
        c.execute(text("SELECT pg_notify(:ch, :p)"),
                  {"ch": CHANNEL, "p": json.dumps(note, ensure_ascii=False, default=str)})
        c.commit()


def _dsn() -> str:
    from app.db import database

    url = database.engine.url.set(drivername="postgresql")
    return url.render_as_string(hide_password=False)


class Listener:
    """One LISTEN connection per API replica; ``deliver(user_id, payload)`` pushes to local sockets."""

    def __init__(self, deliver: Callable[[int, Dict[str, Any]], None],
                 on_gap: Optional[Callable[[], None]] = None, dsn: Optional[str] = None) -> None:
        self.deliver = deliver
        self.on_gap = on_gap
        self._dsn = dsn
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.connected = threading.Event()
        self.counters = {"delivered": 0, "reconnects": 0, "errors": 0, "dead": 0}
        self.lag = collections.deque(maxlen=1000)        # publish → delivered to local sockets (s)
        self.dead = collections.deque(maxlen=200)         # failed deliveries (replayable from the outbox by seq)
        self.last_seq: Optional[int] = None

    def _handle(self, raw: str) -> None:
        from app.services import task_checkpoints as TC

        note = json.loads(raw)
        uid = int(note["u"])
        payload = note.get("p")
        if payload is None and note.get("seq") is not None:
            payload = TC.outbox_get(int(note["seq"]), uid)
        if payload is not None:
            self.deliver(uid, payload)
            self.counters["delivered"] += 1
            if note.get("seq") is not None:
                self.last_seq = int(note["seq"])
            if note.get("t"):
                self.lag.append(max(0.0, time.time() - float(note["t"])))

    def _run(self) -> None:
        import psycopg2
        import psycopg2.extensions

        first = True
        while not self._stop.is_set():
            conn = None
            try:
                conn = psycopg2.connect(self._dsn or _dsn(), application_name="moj-realtime")
                conn.set_isolation_level(psycopg2.extensions.ISOLATION_LEVEL_AUTOCOMMIT)
                conn.cursor().execute(f"LISTEN {CHANNEL};")
                self.connected.set()
                if not first:
                    self.counters["reconnects"] += 1
                    if self.on_gap:
                        self.on_gap()
                first = False
                while not self._stop.is_set():
                    if select.select([conn], [], [], 5)[0]:
                        conn.poll()
                        while conn.notifies:
                            n = conn.notifies.pop(0)
                            try:
                                self._handle(n.payload)
                            except Exception as e:  # noqa: BLE001 - dead-letter, keep listening
                                self.counters["errors"] += 1
                                self.counters["dead"] += 1
                                self.dead.append({"at": time.time(), "note": n.payload[:300],
                                                  "error": f"{type(e).__name__}: {str(e)[:160]}"})
                                logger.exception("realtime notify delivery failed")
                    else:
                        conn.cursor().execute("SELECT 1")   # keeps the connection checked
            except Exception:  # noqa: BLE001 - reconnect with backoff; outbox covers the gap
                self.connected.clear()
                self.counters["errors"] += 1
                logger.warning("realtime listener disconnected; reconnecting", exc_info=True)
                self._stop.wait(2)
            finally:
                self.connected.clear()
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:  # noqa: BLE001
                        pass

    def start(self) -> "Listener":
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="MojRealtimeListener")
        self._thread.start()
        if self not in _listeners:
            _listeners.append(self)
        return self

    def stop(self) -> None:
        self._stop.set()
        if self in _listeners:
            _listeners.remove(self)

    def stats(self) -> Dict[str, Any]:
        lag = sorted(self.lag)

        def pct(q):
            return round(lag[min(len(lag) - 1, int(q * len(lag)))], 4) if lag else None

        return {"connected": self.connected.is_set(), **self.counters, "last_seq": self.last_seq,
                "lag_p50_s": pct(.5), "lag_p95_s": pct(.95), "lag_p99_s": pct(.99), "lag_n": len(lag),
                "dead_letters": list(self.dead)[-10:]}

    def wait_connected(self, timeout: float = 10.0) -> bool:
        return self.connected.wait(timeout)


def transport() -> str:
    """``notify`` when roles are split across processes (or forced); ``local`` = in-process sink (one process)."""
    import os

    from app.core import service_runtime as SR

    mode = (os.getenv("MOJ_REALTIME_TRANSPORT") or "auto").strip().lower()
    if mode in ("notify", "local"):
        return mode
    return "notify" if SR.split() else "local"


def stats() -> Dict[str, Any]:
    """Outbox depth/retention (the durable stream) + every local listener (consumer lag, reconnects, DLQ)."""
    from sqlalchemy import func

    from app.db.models import RealtimeOutbox
    from app.services import task_checkpoints as TC

    out: Dict[str, Any] = {"transport": transport(), "channel": CHANNEL,
                           "listeners": [x.stats() for x in list(_listeners)]}
    db = TC._session()
    try:
        n, max_seq, oldest = db.query(func.count(RealtimeOutbox.id), func.max(RealtimeOutbox.id),
                                      func.min(RealtimeOutbox.created_at)).one()
    finally:
        db.close()
    out["outbox"] = {"rows": int(n or 0), "max_seq": max_seq, "oldest": oldest.isoformat() if oldest else None,
                     "retention_hours": round(TC._OUTBOX_KEEP.total_seconds() / 3600, 1),
                     "replay_limit": TC._OUTBOX_MAX_REPLAY}
    for x in out["listeners"]:
        x["behind_seq"] = (max_seq - x["last_seq"]) if (max_seq and x.get("last_seq")) else None
    return out
