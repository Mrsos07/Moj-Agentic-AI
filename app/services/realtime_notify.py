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

import json
import logging
import select
import threading
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger("app.realtime_notify")

CHANNEL = "moj_realtime"
_INLINE_LIMIT = 7000          # PostgreSQL caps a NOTIFY payload at 8000 bytes


def publish(user_id: Optional[int], payload: Dict[str, Any]) -> None:
    from sqlalchemy import text

    from app.db import database
    from app.services import task_checkpoints as TC

    if user_id is None:
        return
    stored = TC.outbox_record(user_id, payload)
    if "seq" in stored:
        note = {"u": int(user_id), "seq": stored["seq"]}
    else:
        note = {"u": int(user_id), "p": payload}
        if len(json.dumps(note, ensure_ascii=False, default=str).encode("utf-8")) > _INLINE_LIMIT:
            stored = TC.outbox_record(user_id, payload, force=True)
            note = {"u": int(user_id), "seq": stored.get("seq")} if "seq" in stored else None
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
        self.counters = {"delivered": 0, "reconnects": 0, "errors": 0}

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
                            except Exception:  # noqa: BLE001
                                self.counters["errors"] += 1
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
        return self

    def stop(self) -> None:
        self._stop.set()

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
