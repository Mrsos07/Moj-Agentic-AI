"""Bulkheads: separate concurrency limits for LLM, browser (Playwright/X Suite) and MCP work in one process.

Without them a burst of one class (ten cycles all reading the timeline in Chrome) held every worker thread and
starved the rest (no LLM call could run, chat stalled). Each class has its own slots and a bounded wait:

| name | default | env | covers |
|---|---|---|---|
| ``llm`` | 16 | ``BULKHEAD_LLM`` / ``AEOS_LLM_CONCURRENCY`` | every RoutedLLMProvider call |
| ``browser`` | 2 | ``BULKHEAD_BROWSER`` | X Suite requests and the Playwright X MCP server |
| ``mcp`` | 8 | ``BULKHEAD_MCP`` | every other MCP tool call |

Waiting longer than ``BULKHEAD_<NAME>_WAIT_SECONDS`` raises ``Saturated`` — the caller fails fast and the cycle
records why, instead of queueing forever. Limits are per process: across N worker containers the total is N×limit.
"""
from __future__ import annotations

import os
import threading
import time
from typing import Callable, Dict, Optional

_DEFAULTS = {"llm": (16, 120.0), "browser": (2, 180.0), "mcp": (8, 60.0)}


class Saturated(RuntimeError):
    """No slot became free within the bulkhead's wait limit."""


class Bulkhead:
    def __init__(self, name: str, size: int, wait_s: float) -> None:
        self.name, self.size, self.wait_s = name, max(1, int(size)), float(wait_s)
        self._sem = threading.BoundedSemaphore(self.size)
        self._lock = threading.Lock()
        self.in_use = 0
        self.counters = {"acquired": 0, "waited": 0, "rejected": 0}

    def acquire(self, check: Optional[Callable[[], None]] = None, wait_s: Optional[float] = None) -> None:
        deadline = time.monotonic() + (self.wait_s if wait_s is None else wait_s)
        waited = False
        while not self._sem.acquire(timeout=0.5):
            waited = True
            if check is not None:
                check()
            if time.monotonic() >= deadline:
                with self._lock:
                    self.counters["rejected"] += 1
                raise Saturated(f"{self.name} bulkhead saturated ({self.size} in use for {self.wait_s:.0f}s)")
        with self._lock:
            self.in_use += 1
            self.counters["acquired"] += 1
            self.counters["waited"] += int(waited)

    def release(self) -> None:
        with self._lock:
            self.in_use = max(0, self.in_use - 1)
        self._sem.release()

    def __call__(self, check: Optional[Callable[[], None]] = None):
        return _Slot(self, check)

    def stats(self) -> Dict[str, object]:
        return {"size": self.size, "in_use": self.in_use, "wait_s": self.wait_s, **self.counters}


class _Slot:
    def __init__(self, bh: Bulkhead, check) -> None:
        self.bh, self.check = bh, check

    def __enter__(self):
        self.bh.acquire(self.check)
        return self

    def __exit__(self, *exc):
        self.bh.release()
        return False


_pools: Dict[str, Bulkhead] = {}
_plock = threading.Lock()


def _env_int(*names: str, default: int) -> int:
    for n in names:
        raw = os.getenv(n)
        if raw:
            try:
                return int(raw)
            except ValueError:
                pass
    return default


def get(name: str) -> Bulkhead:
    with _plock:
        bh = _pools.get(name)
        if bh is None:
            size, wait = _DEFAULTS.get(name, (4, 60.0))
            extra = ("AEOS_LLM_CONCURRENCY",) if name == "llm" else ()
            size = _env_int(f"BULKHEAD_{name.upper()}", *extra, default=size)
            wait = float(_env_int(f"BULKHEAD_{name.upper()}_WAIT_SECONDS", default=int(wait)))
            bh = _pools[name] = Bulkhead(name, size, wait)
        return bh


def configure(name: str, size: int, wait_s: Optional[float] = None) -> Bulkhead:
    with _plock:
        old = _pools.get(name)
        _pools[name] = Bulkhead(name, size, wait_s if wait_s is not None else (old.wait_s if old else
                                                                              _DEFAULTS.get(name, (4, 60.0))[1]))
        return _pools[name]


def for_mcp_server(server_name: str) -> str:
    return "browser" if server_name in ("x", "playwright_x") else "mcp"


def stats() -> Dict[str, Dict[str, object]]:
    return {n: get(n).stats() for n in ("llm", "browser", "mcp")}
