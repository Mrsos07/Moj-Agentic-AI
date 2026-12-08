"""Periodic jobs owned by exactly one scheduler process at a time (``DbLock("moj_periodic")``).

Without a leader, every process that ran ``startup`` started its own trend scheduler and non-X tick, so two
backends meant two trend collections and every due event handled twice. Now only the lock holder runs:

- the trend detector scheduler (started on gaining leadership, stopped on losing it);
- the non-X schedule tick (every 30 s);
- task reconcile (every 60 s): RUNNING tasks of instances that stopped heartbeating become «interrupted» and
  their owners are told — the cross-process replacement for "mark everything interrupted on boot";
- shared-state and service-registry housekeeping.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("app.periodic")

LOCK_NAME = "moj_periodic"
TICK_S = 5


class Periodic:
    def __init__(self, trend_scheduler=None, scheduler_tick=None, on_interrupted: Optional[Callable] = None,
                 lock=None, owner: Optional[str] = None) -> None:
        from app.aeos.runtime.durable_queue import DbLock
        from app.core import service_runtime as SR

        self.trend = trend_scheduler
        # AsyncIOScheduler (الترند) يُشغَّل داخل حلقة asyncio للتطبيق؛ تغيّر القيادة يحدث في خيط القائد
        # («no running event loop») — نحفظ الحلقة هنا (يُنشأ من startup) ونحيل التشغيل/الإيقاف إليها
        try:
            import asyncio

            self._app_loop = asyncio.get_running_loop()   # لا يُسمى _loop: «الاسم لتابع الخيط» (السطر 117)
        except RuntimeError:
            self._app_loop = None
        self.on_interrupted = on_interrupted
        self.lock = lock or DbLock(LOCK_NAME)
        self.owner = owner or SR.INSTANCE
        self.leader = False
        self._due: Dict[str, float] = {}
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.counters: Dict[str, int] = {"ticks": 0, "reconciled": 0, "leadership_changes": 0}

    def _every(self, name: str, seconds: float) -> bool:
        now = time.monotonic()
        if now >= self._due.get(name, 0.0):
            self._due[name] = now + seconds
            return True
        return False

    def _become(self, leader: bool) -> None:
        if leader == self.leader:
            return
        self.leader = leader
        self.counters["leadership_changes"] += 1
        logger.info("periodic jobs %s on %s", "acquired" if leader else "released", self.owner)
        if self.trend is not None:
            action = self.trend.start if leader else self.trend.stop

            def run():
                try:
                    action()
                except Exception:  # noqa: BLE001
                    logger.exception("trend scheduler %s failed", "start" if leader else "stop")

            loop = getattr(self, "_app_loop", None)
            if loop is not None and loop.is_running():
                loop.call_soon_threadsafe(run)
            else:
                run()

    def reconcile_tasks(self) -> List[Dict[str, Any]]:
        from app.core import service_runtime as SR
        from app.services import task_checkpoints as TC

        tasks = TC.mark_interrupted_on_boot(live_instances=SR.live_instance_ids(stale_s=120))
        if tasks and self.on_interrupted:
            self.on_interrupted(tasks)
        self.counters["reconciled"] += len(tasks)
        return tasks

    def tick(self) -> bool:
        from app.core import service_runtime as SR

        leader = not SR.draining() and self.lock.acquire(self.owner, TICK_S * 6) is not None
        self._become(leader)
        if not leader:
            return False
        self.counters["ticks"] += 1
        jobs = [("non_x_tick", 30, self._non_x), ("reconcile", 60, self.reconcile_tasks),
                ("shared_state", 600, self._purge), ("registry", 86400, SR.prune_registry)]
        for name, every, fn in jobs:
            if self._every(name, every):
                try:
                    fn()
                except Exception:  # noqa: BLE001
                    logger.exception("periodic job %s failed", name)
        return True

    @staticmethod
    def _non_x() -> None:
        from app.scheduler.tick import tick_once

        tick_once()

    @staticmethod
    def _purge() -> None:
        from app.services import shared_state as SS

        SS.purge_expired()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:  # noqa: BLE001
                logger.exception("periodic tick failed")
            self._stop.wait(TICK_S)
        self._become(False)
        try:
            self.lock.release(self.owner)
        except Exception:  # noqa: BLE001
            pass

    def start(self) -> "Periodic":
        if self._thread and self._thread.is_alive():
            return self
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="MojPeriodic")
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()


_periodic: Optional[Periodic] = None


def start(trend_scheduler=None, scheduler_tick=None, on_interrupted: Optional[Callable] = None) -> Periodic:
    global _periodic
    from app.core import service_runtime as SR

    _periodic = _periodic or Periodic(trend_scheduler, scheduler_tick, on_interrupted)
    SR.on_drain(_periodic.stop)
    SR.on_resume(_periodic.start)
    return _periodic.start()


def stop() -> None:
    if _periodic is not None:
        _periodic.stop()
