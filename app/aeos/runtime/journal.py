"""
سجل الأفعال الخارجية (Action Journal): صفّ **قبل** كل فعل على X وصفّ نتيجته **بعده**.

    begin()  ⇒ "proceed" (سُجّل INTENT تحت السياج)  |  "done" (نجح سابقاً)  |  "unknown" (لا نعرف ⇒ لا تكرار)
    finish() ⇒ SUCCEEDED | FAILED (الأداة أكّدت الفشل) | UNKNOWN (استثناء: قد يكون وقع)

``begin`` يتحقق من العقد في المعاملة نفسها (``assert_fence``): عامل فقد عقده لا يبدأ أثراً خارجياً.
``finish`` لا يُسيَّج عمداً: ما وقع على X حقيقة تُسجَّل حتى لو انتهى العقد أثناء الفعل.
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Tuple

from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import IntegrityError

from app.db import database as _DB
from app.db.models import AIEmployee, ActionJournalRecord as A

logger = logging.getLogger("aeos.runtime.journal")

INTENT, SUCCEEDED, FAILED, UNKNOWN = "INTENT", "SUCCEEDED", "FAILED", "UNKNOWN"


class ActionReservationDenied(PermissionError):
    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


def _used_today(entries, key, states, day):
    succeeded = sum(entry.status == SUCCEEDED for entry in entries)
    reserved = len(entries) - succeeded
    counters = [int(state.get("counters", {}).get(key, 0)) for state in states
                if state.get("flags", {}).get("counters_day") == day]
    return max([succeeded, *counters]) + reserved


def _key(job_id: str, capability: str, target: str, ordinal: int) -> str:
    raw = f"{job_id}:{capability}:{target}:{ordinal}"
    return raw if len(raw) <= 255 else f"{job_id}:{capability}:{hashlib.sha256(raw.encode()).hexdigest()}"


def step_key(step_id: str, capability: str, target: str, resume_key: str = "") -> str:
    """مفتاح فعل داخل خطوة سير عمل: ثابت عبر كل محاولات الخطوة ومهامها (لا job ولا ترتيب)،
    فخطوة أُعيدت أو استؤنفت لا تكرر نشراً/إعجاباً/رداً نجح أو ربما وقع."""
    raw = f"wfs:{step_id}:{resume_key or (capability + ':' + (target or ''))}"
    return raw if len(raw) <= 255 else f"wfs:{step_id}:{hashlib.sha256(raw.encode()).hexdigest()}"


class ActionJournal:
    def __init__(self, queue, lease, cycle_id: str, session_factory: Optional[Callable] = None,
                 step_id: Optional[str] = None) -> None:
        self._queue = queue
        self._lease = lease
        self._cycle_id = cycle_id
        self._sf = session_factory or (lambda: _DB.SessionLocal())
        self._ordinals: Dict[Tuple[str, str], int] = {}
        self._step_id = step_id or None

    def begin(self, capability: str, target: str, params: Optional[Dict[str, Any]] = None,
              resume_key: str = "") -> Tuple[str, Optional[int]]:
        n = self._ordinals.get((capability, target), 0) + 1
        self._ordinals[(capability, target)] = n
        key = (step_key(self._step_id, capability, target, resume_key) if self._step_id
               else _key(self._lease.job_id, capability, target or "", n))
        db = self._sf()
        try:
            self._queue.assert_fence(db, self._lease)
            row = db.execute(select(A).where(A.idempotency_key == key)).scalar()
            if row is not None:
                if row.status == SUCCEEDED:
                    return "done", row.id
                if row.status in (INTENT, UNKNOWN):
                    return "unknown", row.id
                row.status, row.fence_token, row.updated_at = INTENT, self._lease.token, datetime.utcnow()
                row.job_id, row.cycle_id = self._lease.job_id, self._cycle_id
            else:
                row = A(idempotency_key=key, job_id=self._lease.job_id, cycle_id=self._cycle_id,
                        employee_id=self._lease.employee_id, capability=capability, target=target or None,
                        status=INTENT, fence_token=self._lease.token, workflow_step_id=self._step_id,
                        request_json=json.dumps({"params": params or {}, "resume_key": resume_key},
                                                ensure_ascii=False, default=str))
                db.add(row)
            self._queue.mark_effects(db, self._lease)
            db.commit()
            return "proceed", row.id
        except IntegrityError:
            db.rollback()
            return "unknown", None
        finally:
            db.close()

    def finish(self, entry_id: Optional[int], status: str, output: Any = None, error: str = "") -> None:
        if entry_id is None:
            return
        db = self._sf()
        try:
            db.execute(update(A).where(A.id == entry_id).values(
                status=status, updated_at=datetime.utcnow(), error=(error or None) and str(error)[:2000],
                result_json=json.dumps(output, ensure_ascii=False, default=str)[:20000] if output is not None else None))
            db.commit()
        except Exception:  # noqa: BLE001 - السجل لا يُسقط التنفيذ؛ يبقى INTENT ⇒ UNKNOWN عند الاستعادة
            db.rollback()
            logger.exception("journal finish failed for entry %s", entry_id)
        finally:
            db.close()

    def reserve_x_action(self, entry_id: int, config, capability: str, username: str, account: str) -> None:
        """Reserve one dispatch under the live lease and the employee's current limits."""
        from ..decision.engine import ENGAGEMENT_BUDGETS, PUBLISHING_CAPABILITIES, cycle_limit, local_now, mention_reply_limit
        from ..employee.models import SchedulerConfig
        from ..security.policy import AUTONOMOUS_X_TOOLS

        if capability not in AUTONOMOUS_X_TOOLS.values():
            raise ActionReservationDenied("x-action-unsupported", "الإجراء غير متاح للتنفيذ التلقائي")

        with self._sf() as db, db.begin():
            self._queue.assert_fence(db, self._lease, lock=True)
            employee = db.get(AIEmployee, self._lease.employee_id, with_for_update=True)
            if (not employee or employee.user_id != self._lease.tenant_id or employee.status != "active"
                    or employee.platform != "x" or employee.account_username != username
                    or (employee.cookie_label or employee.account_username) != account):
                raise ActionReservationDenied("x-account-changed", "تغيّر ربط حساب الوكيل قبل التنفيذ")
            entry = db.get(A, entry_id, with_for_update=True)
            if (not entry or entry.status != INTENT or entry.job_id != self._lease.job_id
                    or entry.fence_token != self._lease.token or entry.employee_id != employee.id
                    or entry.capability != capability or entry.workflow_step_id != self._step_id):
                raise ActionReservationDenied("x-journal-mismatch", "لا يوجد إجراء صالح لهذه الدورة")
            if entry.autonomous_publish_at is not None:
                raise ActionReservationDenied("x-already-attempted", "سُجّلت محاولة لهذا الإجراء، وتوقّف التنفيذ لمنع التكرار")

            rules = json.loads(employee.business_rules_json or "{}")
            scheduler = SchedulerConfig.from_dict(json.loads(employee.scheduler_json or "{}"))
            now = local_now(SimpleNamespace(scheduler=scheduler))
            midnight = now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).replace(tzinfo=None)
            day = now.date().isoformat()
            publishing = capability in PUBLISHING_CAPABILITIES
            group = PUBLISHING_CAPABILITIES if publishing else (capability,)
            mention = capability == "reply_to_user" and _mention_reply(entry.request_json)
            cycle_max = mention_reply_limit(rules) if mention else cycle_limit(capability, rules)
            if (capability in rules.get("blocked_capabilities", []) or cycle_limit(capability, rules) <= 0 or cycle_max <= 0
                    or "x" not in json.loads(employee.mcp_servers_json or "[]")):
                raise ActionReservationDenied("x-action-disabled", "الإجراء متوقف وفق إعدادات هذا الوكيل")

            today = or_(A.autonomous_publish_at >= midnight,
                        and_(A.status.in_((SUCCEEDED, UNKNOWN)), A.updated_at >= midnight))
            rows = db.execute(select(A.capability, A.status, A.request_json, (A.cycle_id == self._cycle_id).label("in_cycle"),
                                     today.label("today")).where(
                A.employee_id == employee.id, A.id != entry_id, A.capability.in_(group),
                or_(today, and_(A.cycle_id == self._cycle_id,
                               or_(A.autonomous_publish_at.is_not(None), A.status.in_((SUCCEEDED, UNKNOWN)))))
            )).all()
            cycle_rows = [row for row in rows if row.in_cycle and (
                capability != "reply_to_user" or _mention_reply(row.request_json) == mention)]
            if len(cycle_rows) >= cycle_max:
                raise ActionReservationDenied("x-cycle-limit", "بلغ الوكيل سقف الإجراء في هذه الدورة")
            daily = [row for row in rows if row.today]
            states = (json.loads(employee.runtime_state_json or "{}"), config.runtime_state.to_dict())
            if publishing:
                limit = min(int(rules.get("daily_post_target", 1)), int(rules.get("max_posts_per_day", 999)))
                if _used_today(daily, "posts_today", states, day) >= limit:
                    raise ActionReservationDenied("publish-daily-limit", "بلغ الوكيل سقف النشر اليومي")
            elif not mention:
                counter, rule, default = ENGAGEMENT_BUDGETS[capability]
                if _used_today(daily, counter, states, day) >= int(rules.get(rule, default)):
                    raise ActionReservationDenied("engagement-daily-limit", "بلغ الوكيل سقف التفاعل اليومي")
            if capability == "publish_thread":
                threads = [row for row in daily if row.capability == "publish_thread"]
                if not rules.get("allow_threads", True) or _used_today(threads, "threads_today", states, day) >= int(rules.get("daily_thread_target", 1)):
                    raise ActionReservationDenied("publish-thread-limit", "بلغ الوكيل سقف الثريدات اليومي أو أُوقف نشرها")
            entry.autonomous_publish_at = now.astimezone(timezone.utc).replace(tzinfo=None)


def _mention_reply(request_json):
    return bool((json.loads(request_json or "{}").get("params") or {}).get("is_mention_reply"))


def entries(job_id: Optional[str] = None, cycle_id: Optional[str] = None,
            employee_id: Optional[str] = None) -> List[Dict[str, Any]]:
    db = _DB.SessionLocal()
    try:
        q = select(A).order_by(A.id)
        if job_id:
            q = q.where(A.job_id == job_id)
        if cycle_id:
            q = q.where(A.cycle_id == cycle_id)
        if employee_id:
            q = q.where(A.employee_id == employee_id)
        out = []
        for r in db.execute(q).scalars():
            try:
                req = json.loads(r.request_json or "{}")
            except ValueError:
                req = {}
            out.append({"id": r.id, "key": r.idempotency_key, "job_id": r.job_id, "cycle_id": r.cycle_id,
                        "capability": r.capability, "target": r.target, "status": r.status,
                        "fence_token": r.fence_token, "resume_key": req.get("resume_key") or "",
                        "error": r.error})
        return out
    finally:
        db.close()


def unresolved_for_task(task_id: str) -> List[Dict[str, Any]]:
    """أفعال مهمة مقطوعة بلا نتيجة مؤكَّدة (INTENT/UNKNOWN) — الاستئناف يتخطّاها ويبلّغ المالك."""
    if not task_id or not task_id.startswith("cycle_"):
        return []
    return [e for e in entries(cycle_id=task_id[len("cycle_"):]) if e["status"] in (INTENT, UNKNOWN)]
