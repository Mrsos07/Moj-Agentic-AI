"""Process roles, configuration validation, health, and the service registry.

One image, several roles (``MOJ_ROLES``, comma-separated; default ``all`` = everything in one process, which is
how ``python run.py`` keeps working locally):

| role | runs | replicas |
|---|---|---|
| ``api`` | HTTP API + WebSocket realtime gateway (NOTIFY listener) | N (stateless; sessions/state in PG/Redis) |
| ``workers`` | durable AEOS worker pool, memory indexer, graph ingest | N (leases + fencing) |
| ``scheduler`` | wake scheduler, campaign runner, periodic jobs (trends, non-X tick, memory sweep, task reconcile) | 1..2 (leader-elected) |
| ``browser`` | X Suite + LoginX servers (Playwright/Chrome) | 1 (X sessions and the browser lock are per host) |
| ``identity`` | identity image/text server | 1 |

Every process registers in ``service_instances`` and heartbeats; ``desired_state=DRAINING`` (set from the admin API)
makes it stop taking new work while it finishes what it holds; readiness turns false while draining.
"""
from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
import uuid
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("app.service_runtime")

ALL_ROLES = ("api", "workers", "scheduler", "browser", "identity")
INSTANCE = os.getenv("MOJ_INSTANCE_ID") or f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
VERSION = os.getenv("MOJ_VERSION", "")
HEARTBEAT_S = 10
STALE_S = 45

_started = time.time()
_draining = threading.Event()
_ready_marks: Dict[str, bool] = {}
_drain_hooks: List[Callable[[], None]] = []
_resume_hooks: List[Callable[[], None]] = []
_thread: Optional[threading.Thread] = None
_stop = threading.Event()


def roles() -> List[str]:
    return parse_roles(os.getenv("MOJ_ROLES"))


def parse_roles(raw: Optional[str]) -> List[str]:
    raw = (raw or "all").strip().lower()
    if raw in ("", "all", "*"):
        return list(ALL_ROLES)
    out = [r.strip() for r in raw.split(",") if r.strip()]
    unknown = [r for r in out if r not in ALL_ROLES]
    if unknown:
        raise ValueError(f"MOJ_ROLES has unknown role(s) {unknown}; allowed: {', '.join(ALL_ROLES)} or all")
    return out


def has(role: str) -> bool:
    return role in roles()


def split() -> bool:
    """True when this process runs only some roles (the others live in other processes/containers)."""
    return set(roles()) != set(ALL_ROLES)


# ─────────────────────────── configuration validation ───────────────────────────
def validate(env: Optional[Dict[str, str]] = None) -> List[str]:
    """Problems that would make this process misbehave; an empty list means OK. Called before startup."""
    env = dict(os.environ if env is None else env)
    problems: List[str] = []
    try:
        mine = parse_roles(env.get("MOJ_ROLES"))
    except ValueError as exc:
        return [str(exc)]
    url = env.get("DATABASE_URL", "")
    if not url.startswith("postgresql"):
        problems.append("DATABASE_URL must point to PostgreSQL (the only application database).")
    if set(mine) != set(ALL_ROLES):
        if (env.get("AEOS_RUNTIME") or "legacy").strip().lower() != "durable" and {"workers", "scheduler", "api"} & set(mine):
            problems.append("Split roles need AEOS_RUNTIME=durable: the legacy in-memory queue only works when the "
                            "scheduler and the workers share one process.")
        if "browser" not in mine and {"api", "workers", "scheduler"} & set(mine):
            for name in ("XSUITE_URL", "LOGINX_URL"):
                if not env.get(name):
                    problems.append(f"{name} is required when the browser role runs elsewhere (e.g. http://browser:5789).")
        if "identity" not in mine and "api" in mine and not env.get("IDENTITY_URL"):
            problems.append("IDENTITY_URL is required when the identity role runs elsewhere (e.g. http://identity:5990).")
        if "api" not in mine and {"browser"} & set(mine) and not env.get("BACKEND_INTERNAL_URL"):
            problems.append("BACKEND_INTERNAL_URL is required for browser callbacks (e.g. http://backend:8000).")
    for name in ("JWT_SECRET_KEY", "ENCRYPTION_KEY"):
        if not (env.get(name) or "").strip():
            problems.append(f"{name} is required.")
    for name, lo, hi in (("AEOS_WORKERS", 1, 64), ("BULKHEAD_LLM", 1, 256), ("BULKHEAD_BROWSER", 1, 32),
                         ("BULKHEAD_MCP", 1, 64)):
        raw = env.get(name)
        if raw:
            try:
                if not lo <= int(raw) <= hi:
                    raise ValueError
            except ValueError:
                problems.append(f"{name}={raw!r} must be an integer between {lo} and {hi}.")
    return problems


# ─────────────────────────── service discovery ───────────────────────────
def service_url(name: str, default_port: int) -> str:
    """Base URL of an internal service: ``<NAME>_URL`` (compose DNS, e.g. http://browser:5789) or this host."""
    explicit = (os.getenv(f"{name.upper()}_URL") or "").strip().rstrip("/")
    return explicit or f"http://127.0.0.1:{int(os.getenv(f'{name.upper()}_PORT', str(default_port)))}"


def backend_internal_url() -> str:
    return (os.getenv("BACKEND_INTERNAL_URL") or f"http://127.0.0.1:{os.getenv('PORT', '8000')}").rstrip("/")


# ─────────────────────────── readiness / draining ───────────────────────────
def mark_ready(component: str, ok: bool = True) -> None:
    _ready_marks[component] = bool(ok)


_disabled: Dict[str, str] = {}


def mark_disabled(component: str, reason: str) -> None:
    """A component intentionally off (missing optional config): ready, with the reason shown in readiness."""
    _disabled[component] = reason


def on_drain(fn: Callable[[], None]) -> None:
    _drain_hooks.append(fn)


def on_resume(fn: Callable[[], None]) -> None:
    _resume_hooks.append(fn)


def draining() -> bool:
    return _draining.is_set()


def drain(reason: str = "") -> None:
    if _draining.is_set():
        return
    _draining.set()
    logger.warning("draining %s: %s", INSTANCE, reason or "requested")
    for fn in list(_drain_hooks):
        try:
            fn()
        except Exception:  # noqa: BLE001
            logger.exception("drain hook failed")
    _beat()


def resume() -> None:
    if not _draining.is_set():
        return
    _draining.clear()
    logger.warning("resuming %s", INSTANCE)
    for fn in list(_resume_hooks):
        try:
            fn()
        except Exception:  # noqa: BLE001
            logger.exception("resume hook failed")
    _beat()


def liveness() -> Dict[str, Any]:
    return {"ok": True, "instance": INSTANCE, "roles": roles(), "uptime_s": int(time.time() - _started)}


def readiness() -> Dict[str, Any]:
    """Ready = database reachable at the schema head, every started component ready, and not draining."""
    checks: Dict[str, Any] = {}
    try:
        from app.db import database, migrations

        with database.engine.connect() as c:
            c.exec_driver_sql("SELECT 1")
        cur, head = migrations.current_revision(database.engine), migrations.head_revision()
        checks["database"] = cur == head or f"schema {cur} != {head}"
    except Exception as exc:  # noqa: BLE001
        checks["database"] = f"{type(exc).__name__}: {exc}"[:200]
    checks.update({k: v for k, v in _ready_marks.items()})
    if _draining.is_set():
        checks["draining"] = "instance is draining"
    ok = all(v is True for k, v in checks.items() if k != "draining") and not _draining.is_set()
    out = {"ok": ok, "instance": INSTANCE, "roles": roles(), "checks": checks}
    if _disabled:
        out["disabled"] = dict(_disabled)
    return out


# ─────────────────────────── registry ───────────────────────────
def _session():
    from app.db.database import SessionLocal

    return SessionLocal()


def _beat() -> Optional[str]:
    """Upsert this instance's row; return the desired state an operator set for it (if any)."""
    from app.db.models import ServiceInstance as SI

    now = datetime.utcnow()
    state = "DRAINING" if _draining.is_set() else ("RUNNING" if all(_ready_marks.values() or [True]) else "STARTING")
    try:
        with _session() as db:
            row = db.get(SI, INSTANCE)
            if row is None:
                row = SI(id=INSTANCE, roles=",".join(roles()), host=socket.gethostname(), pid=os.getpid(),
                         version=VERSION[:64] or None, started_at=datetime.utcfromtimestamp(_started))
                db.add(row)
            row.state, row.heartbeat_at = state, now
            row.details = json.dumps({"ready": dict(_ready_marks)}, ensure_ascii=False)
            desired = row.desired_state
            db.commit()
            return desired
    except Exception:  # noqa: BLE001 - registry is observability; the process keeps working
        logger.debug("service heartbeat failed", exc_info=True)
        return None


def _loop() -> None:
    while not _stop.wait(HEARTBEAT_S):
        desired = _beat()
        if desired == "DRAINING" and not _draining.is_set():
            drain("operator request")
        elif desired == "RUNNING" and _draining.is_set():
            resume()


def start_registry() -> None:
    global _thread
    _beat()
    if _thread and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, daemon=True, name="MojServiceRegistry")
    _thread.start()


def stop_registry() -> None:
    from app.db.models import ServiceInstance as SI

    _stop.set()
    try:
        with _session() as db:
            db.query(SI).filter(SI.id == INSTANCE).update({SI.state: "STOPPED", SI.heartbeat_at: datetime.utcnow()})
            db.commit()
    except Exception:  # noqa: BLE001
        pass


def instances(include_stopped: bool = False, stale_s: int = STALE_S) -> List[Dict[str, Any]]:
    from app.db.models import ServiceInstance as SI

    now = datetime.utcnow()
    with _session() as db:
        rows = db.query(SI).order_by(SI.started_at.desc()).all()
        out = []
        for r in rows:
            alive = bool(r.heartbeat_at and now - r.heartbeat_at < timedelta(seconds=stale_s)) and r.state != "STOPPED"
            if not alive and not include_stopped:
                continue
            out.append({"id": r.id, "roles": r.roles.split(","), "host": r.host, "pid": r.pid, "state": r.state,
                        "desired_state": r.desired_state, "alive": alive, "version": r.version,
                        "started_at": r.started_at.isoformat(timespec="seconds") + "Z" if r.started_at else None,
                        "heartbeat_at": r.heartbeat_at.isoformat(timespec="seconds") + "Z" if r.heartbeat_at else None,
                        "details": json.loads(r.details) if r.details else {}})
        return out


def live_instance_ids(stale_s: int = STALE_S) -> set:
    return {i["id"] for i in instances(stale_s=stale_s)} | {INSTANCE}


def request_state(instance_id: str, desired: str) -> bool:
    if desired not in ("DRAINING", "RUNNING"):
        raise ValueError("desired state must be DRAINING or RUNNING")
    from app.db.models import ServiceInstance as SI

    with _session() as db:
        n = db.query(SI).filter(SI.id == instance_id).update({SI.desired_state: desired})
        db.commit()
    if n and instance_id == INSTANCE:
        drain("operator request") if desired == "DRAINING" else resume()
    return bool(n)


def prune_registry(older_than_s: int = 7 * 86400) -> int:
    from app.db.models import ServiceInstance as SI

    with _session() as db:
        n = db.query(SI).filter(SI.heartbeat_at < datetime.utcnow() - timedelta(seconds=older_than_s)).delete()
        db.commit()
        return n
