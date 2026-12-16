"""Process-local activity for dashboard tool calls."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

_current: ContextVar[dict | None] = ContextVar("current_operation", default=None)


def phase(service: str, state: str) -> None:
    entry = _current.get()
    if entry is not None and entry["state"] == "running":
        entry["services"][service] = state


@contextmanager
def track(service: str):
    entry = _current.get()
    if entry is None:
        yield
        return
    pending = entry["pending"]
    pending[service] = pending.get(service, 0) + 1
    phase(service, "running")
    state = "done"
    try:
        yield
    except BaseException:
        state = "error"
        raise
    finally:
        pending[service] -= 1
        if not pending[service]:
            phase(service, state)
