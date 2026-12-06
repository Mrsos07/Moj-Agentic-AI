"""Browser pool for every X browser task: reused browser processes, one fresh context per task.

Before: every X action started a Playwright driver and a new Chrome, used it once and killed it, behind one
process-wide RLock. Now a fixed set of worker threads each owns ONE Playwright driver and ONE browser process,
reused across tasks; every task gets its own context (own cookies, storage, cache) and every context it opened is
closed when the task ends, so two accounts never share state even on the same browser.

Sync Playwright objects are bound to the thread that created them, so a task is a whole function that runs on the
worker thread (``submit``). Inside it, ``sync_playwright()``/``launch_browser()`` from ``captcha_browser`` hand out
the worker's driver and browser (``on_worker()``), so the X modules did not change.

Limits (env, defaults):
- ``BROWSER_POOL_SIZE`` (2) concurrent browser tasks per process; capped at ``CLOAKBROWSER_MAX_SESSIONS`` when the
  engine is CloakBrowser (its licence counts browser processes).
- ``BROWSER_TASK_TIMEOUT_SECONDS`` (600) per task. On expiry the worker's browser processes are killed, so the
  stuck task fails on its own thread and the worker relaunches (the caller gets ``TimeoutError`` right away).
- ``BROWSER_QUEUE_WAIT_SECONDS`` (900): no worker free within this time raises ``PoolSaturated``.
- ``BROWSER_MAX_PAGES`` (8) per context: extra pages (popups) are closed.
- ``BROWSER_MAX_LIFETIME_SECONDS`` (1800) / ``BROWSER_MAX_TASKS`` (50) per browser process, then it is recycled.
- ``BROWSER_IDLE_SECONDS`` (300; 60 with CloakBrowser so the licence seat frees up) closes an idle browser.
- ``BROWSER_MAX_RSS_MB`` (1500) / ``BROWSER_MAX_FDS`` (4096) per worker's process tree: recycled after the task.
CPU and total RAM are container limits (compose ``browser``/``worker``).

Standard library + psutil only: it is loaded by path (``moj_browser_pool``) from processes without the app package.
"""
from __future__ import annotations

import atexit
import collections
import concurrent.futures
import contextlib
import importlib.util
import json
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional

_log = logging.getLogger("moj.browser_pool")
_local = threading.local()


class PoolSaturated(RuntimeError):
    """No browser worker became free within ``BROWSER_QUEUE_WAIT_SECONDS``."""


def _env(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except ValueError:
        return float(default)


def enabled() -> bool:
    """Feature flag ``browser_pool`` (admin override in PG → FEATURE_BROWSER_POOL → BROWSER_POOL → on)."""
    try:
        from app.core import feature_flags

        return feature_flags.enabled("browser_pool")
    except Exception:  # noqa: BLE001 - loaded by path where the app package is missing
        return (os.getenv("BROWSER_POOL", "1") or "1").strip().lower() not in ("0", "false", "off", "no")


def _stealth():
    name = "moj_stealth_browser"
    mod = sys.modules.get(name)
    if mod is None:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name("stealth_browser.py"))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return mod


def _psutil():
    try:
        import psutil
        return psutil
    except ImportError:  # pragma: no cover - psutil is in requirements
        return None


def _tree(pids) -> List[Any]:
    ps = _psutil()
    out = []
    if ps is None:
        return out
    for pid in list(pids):
        try:
            proc = ps.Process(pid)
            out.append(proc)
            out.extend(proc.children(recursive=True))
        except Exception:  # noqa: BLE001 - process already gone
            pass
    return out


def _footprint(pids) -> Dict[str, float]:
    rss, fds = 0, 0
    for proc in _tree(pids):
        try:
            rss += proc.memory_info().rss
            fds += proc.num_fds() if hasattr(proc, "num_fds") else proc.num_handles()
        except Exception:  # noqa: BLE001
            pass
    return {"rss_mb": round(rss / 2 ** 20, 1), "fds": fds}


class PooledBrowser:
    """The worker's browser as one task sees it: ``close()`` closes only this task's contexts."""

    def __init__(self, real, max_pages: int) -> None:
        self._real, self._max_pages, self._contexts = real, max_pages, []

    def __getattr__(self, name):
        return getattr(self._real, name)

    def new_context(self, **kwargs):
        ctx = self._real.new_context(**kwargs)
        self._contexts.append(ctx)

        def cap(page):
            if len(ctx.pages) > self._max_pages:
                _log.warning("context reached %d pages — closing the extra page %s", self._max_pages, page.url)
                with contextlib.suppress(Exception):
                    page.close()

        ctx.on("page", cap)
        return ctx

    def new_page(self, **kwargs):
        return self.new_context(**kwargs).new_page()

    @property
    def contexts(self):
        return [c for c in self._contexts if c in self._real.contexts]

    def close(self, **_kw) -> None:
        for ctx in self._contexts:
            with contextlib.suppress(Exception):
                ctx.close()
        self._contexts.clear()

    def is_connected(self) -> bool:
        return self._real.is_connected()


class _Slot:
    __slots__ = ("browser", "born", "tasks", "pids", "dead")

    def __init__(self, browser, pids) -> None:
        self.browser, self.born, self.tasks, self.pids, self.dead = browser, time.monotonic(), 0, pids, False


class _Task:
    __slots__ = ("fn", "future", "affinity", "queued_at")

    def __init__(self, fn, affinity) -> None:
        self.fn, self.affinity, self.queued_at = fn, affinity, time.monotonic()
        self.future: concurrent.futures.Future = concurrent.futures.Future()


class _Worker(threading.Thread):
    def __init__(self, pool: "BrowserPool", index: int) -> None:
        super().__init__(name=f"browser-pool-{index}", daemon=True)
        self.pool, self.index = pool, index
        self.inbox: "collections.deque[_Task]" = collections.deque()
        self.wake = threading.Event()
        self.busy = False
        self.stopping = False
        self.pw = None
        self.slots: Dict[str, _Slot] = {}
        self.leases: List[PooledBrowser] = []
        self.last_used = time.monotonic()
        self.driver_pids: set = set()

    # ── inside the worker thread ──
    def run(self) -> None:
        _local.worker = self
        while not self.stopping:
            task = self._next()
            if task is None:
                self._reap(idle=True)
                continue
            self._execute(task)
        self._close_all("shutdown")
        if self.pw is not None:
            with contextlib.suppress(Exception):
                self.pw.stop()

    def _next(self) -> Optional[_Task]:
        self.wake.wait(timeout=5.0)
        with self.pool.lock:
            self.wake.clear()
            if self.inbox:
                self.busy = True
                return self.inbox.popleft()
        return None

    def _execute(self, task: _Task) -> None:
        pool = self.pool
        started = time.monotonic()
        result, error = None, None
        running = task.future.set_running_or_notify_cancel()
        if running:
            try:
                result = task.fn()
            except BaseException as e:  # noqa: BLE001 - goes to the caller
                error = e
                pool._count("tasks_failed")
                if any(s.dead or not _connected(s.browser) for s in self.slots.values()):
                    pool._count("crashes")
            else:
                pool._count("tasks_ok")
        # Cleanup and «free» BEFORE the caller sees the result: its next task for the same account
        # must find this worker idle (affinity) and no context of this task left open.
        for lease in self.leases:
            lease.close()
        self.leases.clear()
        pool._observe("task", time.monotonic() - started)
        self.last_used = time.monotonic()
        self._reap(idle=False)
        with pool.lock:
            self.busy = False
            if task.affinity:
                pool.affinity[task.affinity] = self.index
            pool.free.notify_all()
        if running:
            if error is not None:
                task.future.set_exception(error)
            else:
                task.future.set_result(result)

    def playwright(self):
        if self.pw is None:
            ps = _psutil()
            # Driver = the direct child of this process that appeared during start(). Starts are serialized so
            # two workers never see each other's driver; browsers are then the driver's own children.
            with _start_lock:
                before = _direct_children(ps)
                self.pw = _stealth().sync_playwright().start()
                self.driver_pids = _direct_children(ps) - before
        return self.pw

    def _browser_roots(self) -> set:
        ps = _psutil()
        roots = set()
        for pid in self.driver_pids:
            try:
                roots |= {c.pid for c in ps.Process(pid).children()}
            except Exception:  # noqa: BLE001 - driver gone
                pass
        return roots

    def lease(self, headless: bool, proxy: Optional[Dict[str, str]]) -> PooledBrowser:
        key = json.dumps([bool(headless), proxy or {}], sort_keys=True)
        slot = self.slots.get(key)
        cfg = self.pool.cfg
        reason = None
        if slot is not None:
            if slot.dead or not _connected(slot.browser):
                reason = "crashed"
            elif time.monotonic() - slot.born > cfg["max_lifetime"]:
                reason = "lifetime"
            elif slot.tasks >= cfg["max_tasks"]:
                reason = "max_tasks"
            if reason:
                self._close(key, reason)
                slot = None
        if slot is None:
            slot = self._launch(key, headless, proxy)
        else:
            self.pool._count("reused")
        slot.tasks += 1
        lease = PooledBrowser(slot.browser, int(cfg["max_pages"]))
        self.leases.append(lease)
        return lease

    def _launch(self, key: str, headless: bool, proxy) -> _Slot:
        p = self.playwright()
        before = self._browser_roots() if _psutil() else set()
        t0 = time.monotonic()
        browser = _stealth().launch(p, headless, proxy=proxy)
        self.pool._observe("launch", time.monotonic() - t0)
        pids = (self._browser_roots() - before) if _psutil() else set()
        slot = _Slot(browser, pids)

        def gone(*_):
            slot.dead = True

        with contextlib.suppress(Exception):
            browser.on("disconnected", gone)
        self.slots[key] = slot
        self.pool._count("launched")
        return slot

    def _close(self, key: str, reason: str) -> None:
        slot = self.slots.pop(key, None)
        if slot is None:
            return
        with contextlib.suppress(Exception):
            slot.browser.close()
        self.pool._count(f"recycled_{reason}")

    def _close_all(self, reason: str) -> None:
        for key in list(self.slots):
            self._close(key, reason)

    def _reap(self, idle: bool) -> None:
        cfg = self.pool.cfg
        if idle:
            if self.slots and time.monotonic() - self.last_used > cfg["idle"]:
                self._close_all("idle")
            return
        for key, slot in list(self.slots.items()):
            fp = _footprint(slot.pids)
            if slot.dead or not _connected(slot.browser):
                self._close(key, "crashed")
            elif fp["rss_mb"] > cfg["max_rss_mb"]:
                self._close(key, "memory")
            elif fp["fds"] > cfg["max_fds"]:
                self._close(key, "fds")

    # ── from other threads ──
    def kill(self) -> None:
        """Hard-stop this worker's browsers (task timeout): the task fails on its own thread."""
        ps = _psutil()
        for slot in list(self.slots.values()):
            slot.dead = True
            for proc in reversed(_tree(slot.pids)):
                with contextlib.suppress(Exception):
                    proc.kill()
        if ps is None:
            _log.error("psutil missing: cannot kill a stuck browser")

    def snapshot(self) -> Dict[str, Any]:
        slots = list(self.slots.values())
        fp = {"rss_mb": 0.0, "fds": 0}
        for s in slots:
            f = _footprint(s.pids)
            fp["rss_mb"] += f["rss_mb"]
            fp["fds"] += f["fds"]
        contexts = 0
        for s in slots:
            with contextlib.suppress(Exception):
                contexts += len(s.browser.contexts)
        return {"index": self.index, "busy": self.busy, "queued": len(self.inbox), "browsers": len(slots),
                "contexts": contexts, "tasks_on_browser": [s.tasks for s in slots],
                "age_s": [round(time.monotonic() - s.born) for s in slots], **fp}


_start_lock = threading.Lock()


def _direct_children(ps) -> set:
    if ps is None:
        return set()
    try:
        return {c.pid for c in ps.Process().children()}
    except Exception:  # noqa: BLE001
        return set()


def _connected(browser) -> bool:
    try:
        return bool(browser.is_connected())
    except Exception:  # noqa: BLE001
        return False


class BrowserPool:
    def __init__(self, size: Optional[int] = None) -> None:
        cloak = False
        with contextlib.suppress(Exception):
            cloak = _stealth().engine() == "cloak"
        n = int(size or _env("BROWSER_POOL_SIZE", 2))
        if cloak:
            n = min(n, max(int(_env("CLOAKBROWSER_MAX_SESSIONS", 1)), 1))
        self.size = max(n, 1)
        self.cfg = {
            "task_timeout": _env("BROWSER_TASK_TIMEOUT_SECONDS", 600),
            "queue_wait": _env("BROWSER_QUEUE_WAIT_SECONDS", 900),
            "max_pages": _env("BROWSER_MAX_PAGES", 8),
            "max_lifetime": _env("BROWSER_MAX_LIFETIME_SECONDS", 1800),
            "max_tasks": _env("BROWSER_MAX_TASKS", 50),
            "idle": _env("BROWSER_IDLE_SECONDS", 60 if cloak else 300),
            "max_rss_mb": _env("BROWSER_MAX_RSS_MB", 1500),
            "max_fds": _env("BROWSER_MAX_FDS", 4096),
        }
        self.engine = "cloak" if cloak else "default"
        self.lock = threading.Lock()
        self.free = threading.Condition(self.lock)
        self.affinity: Dict[str, int] = {}
        self.counters: Dict[str, int] = collections.Counter()
        self.samples: Dict[str, Deque[float]] = {k: collections.deque(maxlen=1000)
                                                 for k in ("task", "launch", "nav", "queue")}
        self.nav_failed = 0
        self.workers = [_Worker(self, i) for i in range(self.size)]
        for w in self.workers:
            w.start()

    def _count(self, name: str, n: int = 1) -> None:
        with self.lock:
            self.counters[name] += n

    def _observe(self, kind: str, seconds: float) -> None:
        with self.lock:
            self.samples[kind].append(seconds)

    def _pick(self, affinity: Optional[str]) -> Optional[_Worker]:
        idle = [w for w in self.workers if not w.busy and not w.inbox]
        if affinity and affinity in self.affinity:
            w = self.workers[self.affinity[affinity] % self.size]
            if w in idle:
                self.counters["affinity_hits"] += 1
                return w
        return idle[0] if idle else None

    def submit(self, fn: Callable[[], Any], *, affinity: Optional[str] = None,
               timeout: Optional[float] = None, wait: Optional[float] = None,
               busy_message: Optional[str] = None) -> Any:
        """Run ``fn`` on a browser worker and return its result (re-raising its exception)."""
        current = getattr(_local, "worker", None)
        if current is not None and current.pool is self:
            return fn()                     # nested X call on a worker: already inside a task
        task = _Task(fn, affinity)
        wait_s = self.cfg["queue_wait"] if wait is None else wait
        deadline = time.monotonic() + wait_s
        with self.lock:
            while True:
                worker = self._pick(affinity)
                if worker is not None:
                    worker.busy = True
                    worker.inbox.append(task)
                    worker.wake.set()
                    break
                left = deadline - time.monotonic()
                if left <= 0:
                    self.counters["rejected"] += 1
                    raise PoolSaturated(busy_message or f"browser pool saturated: {self.size} workers busy "
                                                        f"for {int(wait_s)}s")
                self.counters["queued_waits"] += 1
                self.free.wait(timeout=min(left, 1.0))
        self._observe("queue", time.monotonic() - task.queued_at)
        limit = self.cfg["task_timeout"] if timeout is None else timeout
        try:
            return task.future.result(timeout=limit)
        except concurrent.futures.TimeoutError:
            self._count("timeouts")
            worker.kill()
            raise TimeoutError(f"browser task exceeded {int(limit)}s — its browser was killed") from None

    def record_nav(self, seconds: float, ok: bool) -> None:
        self._observe("nav", seconds)
        if not ok:
            self._count("nav_failed")

    def stats(self) -> Dict[str, Any]:
        workers = [w.snapshot() for w in self.workers]
        with self.lock:
            counters = dict(self.counters)
            samples = {k: sorted(v) for k, v in self.samples.items()}

        def pct(values, q):
            return round(values[min(len(values) - 1, int(q * len(values)))], 3) if values else None

        tasks = counters.get("tasks_ok", 0) + counters.get("tasks_failed", 0)
        return {
            "engine": self.engine, "size": self.size, "config": self.cfg,
            "active_browsers": sum(w["browsers"] for w in workers),
            "open_contexts": sum(w["contexts"] for w in workers),
            "busy_workers": sum(1 for w in workers if w["busy"]),
            "rss_mb": round(sum(w["rss_mb"] for w in workers), 1),
            "fds": sum(w["fds"] for w in workers),
            "tasks": tasks,
            "crash_rate": round(counters.get("crashes", 0) / tasks, 4) if tasks else 0.0,
            "latency_s": {k: {"p50": pct(v, 0.5), "p95": pct(v, 0.95), "n": len(v)} for k, v in samples.items()},
            "counters": counters, "workers": workers,
        }

    def shutdown(self, timeout: float = 30.0) -> None:
        for w in self.workers:
            w.stopping = True
            w.wake.set()
        for w in self.workers:
            w.join(timeout=timeout)


_pool: List[BrowserPool] = []
_pool_lock = threading.Lock()


def get() -> BrowserPool:
    with _pool_lock:
        if not _pool:
            _pool.append(BrowserPool())
            atexit.register(_pool[0].shutdown, 10.0)
        return _pool[0]


def reset(size: Optional[int] = None) -> BrowserPool:
    """Tests: replace the process pool (closing the old one's browsers)."""
    with _pool_lock:
        if _pool:
            _pool.pop().shutdown(10.0)
        _pool.append(BrowserPool(size))
        return _pool[0]


def on_worker() -> Optional[_Worker]:
    return getattr(_local, "worker", None)


@contextlib.contextmanager
def worker_playwright():
    """``with sync_playwright() as p`` on a worker: the worker's long-lived driver, not stopped on exit."""
    yield on_worker().playwright()


def lease_browser(headless: bool, proxy: Optional[Dict[str, str]] = None) -> PooledBrowser:
    return on_worker().lease(headless, proxy)


def stats() -> Dict[str, Any]:
    return get().stats() if _pool else {"size": 0, "active_browsers": 0, "note": "pool not started"}
