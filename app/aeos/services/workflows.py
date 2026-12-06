"""
Durable workflow orchestration for team campaigns (replaces the in-process ``_CAMPAIGNS`` dict + ``threading.Timer``).

Records: ``workflows`` (owner, correlation id, deadline, status, the one summary), ``workflow_steps`` (one employee +
one action each), ``workflow_events`` (append-only log) and ``aeos_action_journal`` rows tagged with the step
(the external actions). The state lives in PostgreSQL, so a restart loses nothing:

- **Dispatch has one owner per tick**: only the holder of ``DbLock("aeos_workflows")`` ticks, and every claim is a
  CAS ``PENDING → DISPATCHED`` that bumps ``lease_token`` (SKIP LOCKED on PostgreSQL), so two runners can't dispatch
  the same step.
- **Evidence before reports**: a step's outcome comes from its journal rows first. SUCCEEDED ⇒ the step succeeded
  (with the URL X returned), even if the callback was lost in a crash. INTENT/UNKNOWN ⇒ the step is UNKNOWN and is
  never retried automatically (fail-closed: the owner verifies). Only "no external action started" is retried.
- **Idempotent X actions**: inside a step the journal key is step-scoped (``journal.step_key``), so a retried or
  resumed step can't post, like or reply twice.
- **Callbacks are idempotent**: the first result for an open step wins; repeats are logged as events. A callback
  from a dispatcher whose lease was taken over can only report success.
- **Heartbeats**: a running dispatcher refreshes ``heartbeat_at``; a step whose heartbeat stopped (process died)
  is reclaimed and judged by its evidence.
- **One reliable summary**: when every step is final, or at the deadline, the summary is written to the owner's
  conversation in the same transaction that sets ``summary_sent_at``, so it is delivered exactly once.
"""
from __future__ import annotations

import json
import logging
import os
import re
import socket
import threading
import uuid
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Sequence

from sqlalchemy import func

logger = logging.getLogger("aeos.services.workflows")

RUNNING, COMPLETED, PARTIAL, FAILED, CANCELLED = "RUNNING", "COMPLETED", "PARTIAL", "FAILED", "CANCELLED"
PENDING, DISPATCHED, SUCCEEDED, UNKNOWN, TIMED_OUT = "PENDING", "DISPATCHED", "SUCCEEDED", "UNKNOWN", "TIMED_OUT"
STEP_FINAL = {SUCCEEDED, FAILED, UNKNOWN, TIMED_OUT, CANCELLED}
_TASK_STATUS = {COMPLETED: "succeeded", PARTIAL: "partial", FAILED: "failed", CANCELLED: "cancelled"}
_KIND = {"publish_thread": "ثريد", "publish_content": "منشور", "quote_post": "اقتباس",
         "reply_to_user": "رد", "retweet_post": "إعادة نشر", "like_post": "إعجاب"}
_TRANSIENT = re.compile(r"timed?\s*out|timeout|connection|network|reset by peer|temporar|unavailable|"
                        r"\b50[234]\b|ECONN|مهلة|الشبكة|انقطع|مشغول", re.IGNORECASE)
INSTANCE = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"


def _int(name: str, default: int) -> int:
    try:
        return max(int(os.getenv(name, str(default))), 0)
    except ValueError:
        return default


def _session():
    from app.db.database import SessionLocal

    return SessionLocal()


def _models():
    from app.db.models import ActionJournalRecord, Workflow, WorkflowEvent, WorkflowStep

    return Workflow, WorkflowStep, WorkflowEvent, ActionJournalRecord


def _locked(q, db):
    return q.with_for_update() if db.get_bind().dialect.name == "postgresql" else q


def _event(db, workflow_id: str, type_: str, step_id: Optional[str] = None, correlation: Optional[str] = None,
           **data: Any) -> None:
    _, _, E, _ = _models()
    db.add(E(workflow_id=workflow_id, step_id=step_id, type=type_, correlation_id=correlation,
             data_json=json.dumps(data, ensure_ascii=False, default=str)[:8000] if data else None))


def transient(detail: str) -> bool:
    return bool(_TRANSIENT.search(detail or ""))


# ─────────────────────────── creation ───────────────────────────
def create_campaign(user_id: int, session_id: Optional[str], topic: str, steps: Sequence[Dict[str, Any]],
                    timeout_s: Optional[int] = None, correlation_id: Optional[str] = None) -> str:
    """``steps``: ``{employee_id, handle, payload, caps, label}``. One transaction: workflow, steps, events, task."""
    W, S, _, _ = _models()
    now = datetime.utcnow()
    wid = "wf_" + uuid.uuid4().hex[:16]
    if correlation_id is None:
        from app.aeos.security import gateway

        correlation_id = getattr(gateway.current.get(), "correlation", None) or uuid.uuid4().hex
    deadline = now + timedelta(seconds=timeout_s if timeout_s is not None else _int("WORKFLOW_CAMPAIGN_TIMEOUT_SECONDS", 2400))
    db = _session()
    try:
        db.add(W(id=wid, kind="campaign", user_id=int(user_id), session_id=session_id, title=topic[:500],
                 status=RUNNING, correlation_id=str(correlation_id)[:64], deadline_at=deadline,
                 created_at=now, updated_at=now))
        db.flush()
        _event(db, wid, "created", correlation=correlation_id, topic=topic[:200], steps=len(steps))
        for i, s in enumerate(steps, 1):
            sid = f"ws_{uuid.uuid4().hex[:16]}"
            payload = {**s["payload"], "workflow_id": wid, "workflow_step_id": sid}
            caps = list(s["caps"])
            db.add(S(id=sid, workflow_id=wid, seq=i, employee_id=s["employee_id"], handle=s["handle"],
                     action=caps[0] if caps else "publish_content", label=(s.get("label") or "")[:300],
                     payload_json=json.dumps(payload, ensure_ascii=False, default=str),
                     expected_caps_json=json.dumps(caps), status=PENDING, attempts=0,
                     max_attempts=_int("WORKFLOW_STEP_MAX_ATTEMPTS", 3), available_at=now,
                     created_at=now, updated_at=now))
            _event(db, wid, "step_created", sid, correlation_id, handle=s["handle"], label=s.get("label"))
        db.commit()
    finally:
        db.close()
    _mirror(wid)
    kick()
    return wid


# ─────────────────────────── evidence + callbacks ───────────────────────────
def evidence(db, step_id: str) -> Dict[str, Any]:
    """The step's external actions from the journal: what X confirmed, and what might have happened."""
    _, _, _, A = _models()
    rows = db.query(A).filter(A.workflow_step_id == step_id).order_by(A.id).all()
    ok = [r for r in rows if r.status == "SUCCEEDED"]
    url, kind = "", ""
    for r in ok:
        try:
            out = json.loads(r.result_json or "{}") or {}
        except ValueError:
            out = {}
        out = out if isinstance(out, dict) else {}
        url = url or str(out.get("tweet_url") or out.get("url") or "")
        kind = kind or r.capability
    return {"succeeded": len(ok), "uncertain": sum(1 for r in rows if r.status in ("INTENT", "UNKNOWN")),
            "failed": sum(1 for r in rows if r.status == "FAILED"), "url": url, "kind": kind}


def _judge(db, step, ok: bool, url: str, detail: str, kind: str, retryable: bool) -> Dict[str, Any]:
    ev = evidence(db, step.id)
    if ev["succeeded"]:
        return {"status": SUCCEEDED, "url": url or ev["url"], "kind": kind or ev["kind"], "error": None}
    if ev["uncertain"]:
        return {"status": UNKNOWN, "url": "", "kind": kind or "", "error":
                "بدأ الفعل على X ولم تتأكد نتيجته — لن يُكرَّر تلقائياً؛ تحقق من الحساب ثم أعد الخطوة يدوياً إن لم ينشر"}
    if ok:
        return {"status": SUCCEEDED, "url": url, "kind": kind, "error": None}
    if (retryable or transient(detail)) and step.attempts < step.max_attempts:
        return {"status": PENDING, "url": "", "kind": kind, "error": detail}
    return {"status": FAILED, "url": "", "kind": kind, "error": detail or "لم ينجح دون سبب موصوف"}


def record_step_result(step_id: Optional[str], ok: bool, url: str = "", detail: str = "", kind: str = "",
                       retryable: bool = False, task_id: Optional[str] = None,
                       lease_token: Optional[int] = None) -> Optional[str]:
    """Callback from a dispatcher (idempotent). Returns the step's new status, or None if ignored."""
    if not step_id:
        return None
    W, S, _, _ = _models()
    db = _session()
    try:
        step = _locked(db.query(S).filter(S.id == step_id), db).first()
        if step is None:
            return None
        wid = step.workflow_id
        wf = db.get(W, wid)
        if step.status in STEP_FINAL:
            _event(db, step.workflow_id, "duplicate_callback", step.id, wf.correlation_id if wf else None,
                   ok=ok, status=step.status)
            db.commit()
            return None
        verdict = _judge(db, step, ok, url, detail, kind, retryable)
        stale = lease_token is not None and int(lease_token) != int(step.lease_token or 0)
        if stale and verdict["status"] != SUCCEEDED:
            _event(db, step.workflow_id, "stale_callback", step.id, wf.correlation_id if wf else None,
                   ok=ok, detail=(detail or "")[:200])
            db.commit()
            return None
        late = wf is not None and wf.summary_sent_at is not None
        _apply(db, step, verdict, task_id)
        _event(db, step.workflow_id, "late_result" if late else "step_result", step.id,
               wf.correlation_id if wf else None, status=verdict["status"], url=verdict["url"],
               error=(verdict["error"] or "")[:300], attempts=step.attempts)
        db.commit()
        status = verdict["status"]
    finally:
        db.close()
    _mirror(wid)
    if status == PENDING:
        kick()
    maybe_finalize(wid)
    return status


def _apply(db, step, verdict: Dict[str, Any], task_id: Optional[str] = None) -> None:
    now = datetime.utcnow()
    step.status, step.updated_at = verdict["status"], now
    step.error = verdict["error"]
    step.result_url = verdict["url"] or step.result_url
    step.result_kind = verdict["kind"] or step.result_kind
    step.task_id = task_id or step.task_id
    step.lease_owner, step.heartbeat_at = None, None
    if verdict["status"] == PENDING:
        step.available_at = now + timedelta(seconds=min(30 * 2 ** max(step.attempts - 1, 0), 900))
    else:
        step.completed_at = now


def step_open(step_id: Optional[str], lease_token: Optional[int] = None) -> bool:
    """Is this dispatch still the live one for an open step? (A stale resume must not run the cycle again.)"""
    if not step_id:
        return True
    _, S, _, _ = _models()
    with _session() as db:
        step = db.get(S, step_id)
        if step is None or step.status != DISPATCHED:
            return False
        return lease_token is None or int(lease_token) == int(step.lease_token or 0)


def attach_task(step_id: Optional[str], task_id: str) -> None:
    if not step_id:
        return
    _, S, _, _ = _models()
    with _session() as db:
        db.query(S).filter(S.id == step_id).update({S.task_id: task_id}, synchronize_session=False)
        db.commit()


# ─────────────────────────── claiming / heartbeat / reclaim ───────────────────────────
def claim_due(owner: str, limit: int = 4, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    W, S, _, _ = _models()
    now = now or datetime.utcnow()
    db = _session()
    try:
        q = (db.query(S).join(W, W.id == S.workflow_id)
             .filter(S.status == PENDING, S.available_at <= now, W.status == RUNNING, W.deadline_at > now)
             .order_by(S.available_at, S.seq).limit(limit))
        if db.get_bind().dialect.name == "postgresql":
            q = q.with_for_update(of=S, skip_locked=True)
        out = []
        for step in q.all():
            token = int(step.lease_token or 0) + 1
            n = db.query(S).filter(S.id == step.id, S.status == PENDING, S.lease_token == step.lease_token).update(
                {S.status: DISPATCHED, S.lease_owner: owner, S.lease_token: token, S.heartbeat_at: now,
                 S.attempts: S.attempts + 1, S.updated_at: now}, synchronize_session=False)
            if not n:
                continue
            wf = db.get(W, step.workflow_id)
            _event(db, step.workflow_id, "dispatched", step.id, wf.correlation_id, owner=owner,
                   attempt=step.attempts + 1, token=token)
            out.append({"id": step.id, "workflow_id": step.workflow_id, "employee_id": step.employee_id,
                        "handle": step.handle, "label": step.label, "token": token,
                        "payload": json.loads(step.payload_json), "caps": json.loads(step.expected_caps_json),
                        "user_id": wf.user_id, "session_id": wf.session_id, "correlation_id": wf.correlation_id})
        db.commit()
        return out
    finally:
        db.close()


def heartbeat(step_ids: Sequence[str], owner: str) -> int:
    if not step_ids:
        return 0
    _, S, _, _ = _models()
    with _session() as db:
        n = db.query(S).filter(S.id.in_(list(step_ids)), S.status == DISPATCHED, S.lease_owner == owner).update(
            {S.heartbeat_at: datetime.utcnow()}, synchronize_session=False)
        db.commit()
        return n


def reclaim_stale(now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Dispatched steps whose heartbeat stopped: judge by evidence; retry only when nothing started on X."""
    W, S, _, _ = _models()
    now = now or datetime.utcnow()
    cutoff = now - timedelta(seconds=_int("WORKFLOW_HEARTBEAT_TIMEOUT_SECONDS", 90))
    db = _session()
    out, touched = [], set()
    try:
        q = db.query(S).filter(S.status == DISPATCHED, S.heartbeat_at < cutoff)
        if db.get_bind().dialect.name == "postgresql":
            q = q.with_for_update(skip_locked=True)
        for step in q.all():
            wf = db.get(W, step.workflow_id)
            verdict = _judge(db, step, False, "", "انقطع التنفيذ (توقف نبض العامل) قبل أي فعل على X", "", True)
            _apply(db, step, verdict)
            if verdict["status"] == PENDING:
                step.available_at = now
            _event(db, step.workflow_id, "reclaimed", step.id, wf.correlation_id if wf else None,
                   status=verdict["status"], url=verdict["url"])
            out.append({"id": step.id, "status": verdict["status"], "task_id": step.task_id, "user_id": wf.user_id})
            touched.add(step.workflow_id)
        db.commit()
    finally:
        db.close()
    from app.services import task_checkpoints as TC
    for item in out:
        if item["task_id"]:
            try:  # the runner resumes it: the old order checkpoint no longer awaits the owner
                TC.claim_resume(item["task_id"], item["user_id"], TC.RESUMED)
            except Exception:  # noqa: BLE001
                logger.debug("order checkpoint resume claim skipped", exc_info=True)
    for wid in touched:
        _mirror(wid)
        maybe_finalize(wid)
    return out


# ─────────────────────────── finalization ───────────────────────────
def summary_text(wf, steps) -> str:
    ok = sum(1 for s in steps if s.status == SUCCEEDED)
    lines = [f"📣 **نتيجة حملة «{wf.title[:80]}»** — نُفّذ {ok} من {len(steps)}:"]
    for s in steps:
        if s.status == SUCCEEDED:
            kind = _KIND.get(s.result_kind or "", "")
            lines.append(f"- ✅ @{s.handle}: {kind + ' ' if kind else ''}{s.result_url or '(الرابط في محادثته)'}")
        elif s.status == UNKNOWN:
            lines.append(f"- ❓ @{s.handle}: {s.error}")
        elif s.status in (PENDING, DISPATCHED):
            lines.append(f"- ⏳ @{s.handle}: لم يصل خبره قبل انتهاء المهلة — ستظهر نتيجته في سجل الحملة.")
        elif s.status == CANCELLED:
            lines.append(f"- ⛔ @{s.handle}: أُلغيت قبل التنفيذ")
        else:
            lines.append(f"- ❌ @{s.handle}: {s.error or 'لم ينجح دون سبب موصوف'}")
    if ok < len(steps):
        lines.append("\nللإعادة لمن لم ينجح: اكتب «أعد النشر لـ @…» أو أعد الخطوة من سجل الحملة.")
    return "\n".join(lines)


def maybe_finalize(workflow_id: str, now: Optional[datetime] = None, force_status: Optional[str] = None) -> bool:
    """Send the summary once: when all steps are final, at the deadline, or on cancel."""
    W, S, _, _ = _models()
    now = now or datetime.utcnow()
    db = _session()
    sent = None
    try:
        wf = _locked(db.query(W).filter(W.id == workflow_id), db).first()
        if wf is None or wf.summary_sent_at is not None:
            return False
        steps = db.query(S).filter(S.workflow_id == workflow_id).order_by(S.seq).all()
        expired = now >= wf.deadline_at
        if not force_status and not expired and any(s.status not in STEP_FINAL for s in steps):
            return False
        for s in steps:
            if s.status == PENDING:
                s.status, s.error, s.completed_at = (CANCELLED, "أُلغيت الحملة", now) if force_status == CANCELLED \
                    else (TIMED_OUT, "انتهت مهلة الحملة قبل التنفيذ", now)
        ok = sum(1 for s in steps if s.status == SUCCEEDED)
        wf.status = force_status or (COMPLETED if ok == len(steps) else PARTIAL if ok else FAILED)
        wf.summary_text = summary_text(wf, steps)
        wf.summary_sent_at = wf.completed_at = wf.updated_at = now
        _event(db, wf.id, "summary_sent", correlation=wf.correlation_id, status=wf.status, succeeded=ok,
               total=len(steps), expired=expired)
        _write_message(db, wf)
        db.commit()
        sent = (wf.user_id, wf.session_id, wf.summary_text)
    finally:
        db.close()
    _mirror(workflow_id)
    if sent:
        _push(*sent)
    return bool(sent)


def _session_of(db, wf) -> Optional[str]:
    if wf.session_id:
        return wf.session_id
    _, S, _, _ = _models()
    first = db.query(S.handle).filter(S.workflow_id == wf.id).order_by(S.seq).first()
    return f"emp_{first[0]}" if first else None


def _write_message(db, wf) -> None:
    from app.aeos.security import gateway
    from app.services.memory_service import memory_service

    session_id = _session_of(db, wf)
    token = gateway.current.set(None)
    try:
        with gateway.execution(int(wf.user_id), conversation=session_id or ""):
            conv = memory_service.get_or_create_conversation(db=db, user_id=int(wf.user_id), session_id=session_id)
            memory_service.add_message(db=db, conversation_id=conv.id, role="assistant", content=wf.summary_text,
                                       intent="aeos_campaign_result", agent="Coordinator")
    finally:
        gateway.current.reset(token)


def _push(user_id: int, session_id: Optional[str], text: str) -> None:
    from app.services import realtime_bus

    realtime_bus.publish_chat(int(user_id), {
        "type": "assistant_message", "message": text, "session_id": session_id, "account": None,
        "intent": "aeos_campaign_result", "timestamp": datetime.utcnow().isoformat() + "Z"})


def finalize_due(now: Optional[datetime] = None) -> int:
    W, S, _, _ = _models()
    now = now or datetime.utcnow()
    with _session() as db:
        open_ids = [r[0] for r in db.query(W.id).filter(W.status == RUNNING, W.summary_sent_at.is_(None))]
        due = []
        for wid in open_ids:
            wf = db.get(W, wid)
            pending = db.query(func.count(S.id)).filter(S.workflow_id == wid, ~S.status.in_(list(STEP_FINAL))).scalar()
            if wf.deadline_at <= now or not pending:
                due.append(wid)
    return sum(1 for wid in due if maybe_finalize(wid, now))


# ─────────────────────────── owner operations ───────────────────────────
def _owned(db, workflow_id: str, user_id: int):
    W, _, _, _ = _models()
    wf = db.get(W, workflow_id)
    if wf is None or int(wf.user_id) != int(user_id):
        raise LookupError("workflow not found")
    return wf


def cancel(workflow_id: str, user_id: int) -> Dict[str, Any]:
    with _session() as db:
        wf = _owned(db, workflow_id, user_id)
        _event(db, wf.id, "cancel_requested", correlation=wf.correlation_id)
        db.commit()
    maybe_finalize(workflow_id, force_status=CANCELLED)
    return detail(workflow_id, user_id)


def retry_step(workflow_id: str, step_id: str, user_id: int, verified_not_posted: bool = False) -> Dict[str, Any]:
    """Requeue a FAILED/TIMED_OUT step. An UNKNOWN step needs the owner's word that nothing reached X: that is a
    sensitive decision (approval), and it resolves the step's uncertain journal rows as FAILED."""
    W, S, _, A = _models()
    with _session() as db:
        wf = _owned(db, workflow_id, user_id)
        step = _locked(db.query(S).filter(S.id == step_id, S.workflow_id == workflow_id), db).first()
        if step is None:
            raise LookupError("step not found")
        if step.status not in (FAILED, TIMED_OUT, UNKNOWN):
            raise ValueError(f"لا تُعاد خطوة حالتها {step.status}")
        if step.status == UNKNOWN:
            if not verified_not_posted:
                raise PermissionError("الخطوة UNKNOWN: تحقق أن لا شيء نُشر على X ثم أعدها مع verified_not_posted")
            from app.aeos.security.gateway import decision
            decision("workflow.retry_unknown", step.employee_id, {"workflow": workflow_id, "step": step_id},
                     sensitive=True)
            db.query(A).filter(A.workflow_step_id == step_id, A.status.in_(["INTENT", "UNKNOWN"])).update(
                {A.status: "FAILED", A.error: "المالك تحقق أنه لم يقع على X", A.updated_at: datetime.utcnow()},
                synchronize_session=False)
        now = datetime.utcnow()
        step.status, step.error, step.available_at, step.completed_at = PENDING, None, now, None
        step.max_attempts = max(step.max_attempts, step.attempts + 1)
        if wf.summary_sent_at is not None and wf.status != CANCELLED:
            wf.deadline_at = max(wf.deadline_at, now + timedelta(minutes=45))
        _event(db, wf.id, "step_retry", step.id, wf.correlation_id, by="owner", verified=verified_not_posted)
        db.commit()
    _mirror(workflow_id)
    kick()
    return detail(workflow_id, user_id)


def compensate(workflow_id: str, user_id: int) -> Dict[str, Any]:
    """Undo what can be undone: delete the posts this campaign published (owner approval per account via x_batch)."""
    from app.aeos.bootstrap import get_platform
    from app.aeos.security import gateway

    from . import x_control as XC

    _, S, _, _ = _models()
    requested, skipped = [], []
    with _session() as db:
        wf = _owned(db, workflow_id, user_id)
        steps = db.query(S).filter(S.workflow_id == workflow_id, S.status == SUCCEEDED).order_by(S.seq).all()
        targets = [(s.id, s.employee_id, s.handle, s.result_url) for s in steps if s.compensation is None]
        correlation = wf.correlation_id
    repo = get_platform().repository
    for sid, eid, handle, url in targets:
        m = re.search(r"/status/(\d+)", url or "")
        cfg = repo.get(eid)
        if not m or cfg is None:
            skipped.append({"step": sid, "handle": handle, "reason": "لا رابط منشور قابل للحذف"})
            continue
        with gateway.execution(int(user_id)):
            XC.run_background(cfg, "delete_post", [{"tweet_id": m.group(1), "url": url}], {})
        requested.append({"step": sid, "handle": handle, "url": url})
        with _session() as db:
            db.query(S).filter(S.id == sid).update({S.compensation: "REQUESTED"}, synchronize_session=False)
            _event(db, workflow_id, "compensation_requested", sid, correlation, url=url)
            db.commit()
    _mirror(workflow_id)
    return {"requested": requested, "skipped": skipped}


# ─────────────────────────── reads ───────────────────────────
def _step_view(s, actions: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {"id": s.id, "seq": s.seq, "employee_id": s.employee_id, "handle": s.handle, "action": s.action,
            "label": s.label, "status": s.status, "attempts": s.attempts, "max_attempts": s.max_attempts,
            "url": s.result_url, "kind": s.result_kind, "error": s.error, "task_id": s.task_id,
            "compensation": s.compensation, "external_actions": actions,
            "completed_at": s.completed_at.isoformat(timespec="seconds") + "Z" if s.completed_at else None}


def _wf_view(wf, steps=None) -> Dict[str, Any]:
    out = {"id": wf.id, "kind": wf.kind, "title": wf.title, "status": wf.status,
           "correlation_id": wf.correlation_id, "session_id": wf.session_id,
           "deadline_at": wf.deadline_at.isoformat(timespec="seconds") + "Z",
           "created_at": wf.created_at.isoformat(timespec="seconds") + "Z" if wf.created_at else None,
           "completed_at": wf.completed_at.isoformat(timespec="seconds") + "Z" if wf.completed_at else None,
           "summary_sent": wf.summary_sent_at is not None}
    if steps is not None:
        out["steps_total"] = len(steps)
        out["steps_succeeded"] = sum(1 for s in steps if s.status == SUCCEEDED)
    return out


def detail(workflow_id: str, user_id: int) -> Dict[str, Any]:
    _, S, E, A = _models()
    with _session() as db:
        wf = _owned(db, workflow_id, user_id)
        steps = db.query(S).filter(S.workflow_id == workflow_id).order_by(S.seq).all()
        acts: Dict[str, List[Dict[str, Any]]] = {}
        for r in db.query(A).filter(A.workflow_step_id.in_([s.id for s in steps] or [""])).order_by(A.id):
            try:
                out = json.loads(r.result_json or "{}") or {}
            except ValueError:
                out = {}
            acts.setdefault(r.workflow_step_id, []).append({
                "capability": r.capability, "target": r.target, "status": r.status, "error": r.error,
                "url": (out.get("tweet_url") or out.get("url")) if isinstance(out, dict) else None,
                "at": r.updated_at.isoformat(timespec="seconds") + "Z" if r.updated_at else None})
        events = [{"type": e.type, "step_id": e.step_id, "at": e.created_at.isoformat(timespec="seconds") + "Z",
                   "data": json.loads(e.data_json) if e.data_json else {}}
                  for e in db.query(E).filter(E.workflow_id == workflow_id).order_by(E.id)]
        return {**_wf_view(wf, steps), "summary": wf.summary_text,
                "steps": [_step_view(s, acts.get(s.id, [])) for s in steps], "events": events}


def list_for_user(user_id: int, limit: int = 20) -> List[Dict[str, Any]]:
    W, S, _, _ = _models()
    with _session() as db:
        rows = db.query(W).filter(W.user_id == int(user_id)).order_by(W.created_at.desc()).limit(limit).all()
        return [_wf_view(w, db.query(S).filter(S.workflow_id == w.id).all()) for w in rows]


def active(user_id: Optional[int]) -> List[Dict[str, Any]]:
    """Running campaigns for the coordinator prompt («وش صار في الحملة؟»)."""
    if user_id is None:
        return []
    W, S, _, _ = _models()
    now = datetime.utcnow()
    with _session() as db:
        out = []
        for w in db.query(W).filter(W.user_id == int(user_id), W.status == RUNNING).all():
            steps = db.query(S).filter(S.workflow_id == w.id).all()
            out.append({"id": w.id, "topic": w.title, "expected": [s.handle for s in steps],
                        "reported": {s.handle: s.status == SUCCEEDED for s in steps if s.status in STEP_FINAL},
                        "minutes": int((now - w.created_at).total_seconds() // 60) if w.created_at else 0})
        return out


# ─────────────────────────── UI mirror (task log) ───────────────────────────
def _mirror(workflow_id: str) -> None:
    """The campaign as a task in the owner's execution log: progress, final status and the step results."""
    from app.services import task_checkpoints as TC

    W, S, _, _ = _models()
    try:
        with _session() as db:
            wf = db.get(W, workflow_id)
            if wf is None:
                return
            steps = db.query(S).filter(S.workflow_id == workflow_id).order_by(S.seq).all()
            ok = sum(1 for s in steps if s.status == SUCCEEDED)
            final = sum(1 for s in steps if s.status in STEP_FINAL)
            view = TC.mirror(workflow_id, "campaign", wf.user_id, title=f"حملة «{wf.title[:120]}»",
                             session_id=wf.session_id, status=_TASK_STATUS.get(wf.status, "running"),
                             phase="campaign", detail=f"نُفّذ {ok} من {len(steps)}"
                             + (f" · {len(steps) - final} قيد التنفيذ" if final < len(steps) else ""),
                             progress=int(final * 100 / len(steps)) if steps else 0,
                             state={"steps": [{"id": s.id, "handle": s.handle, "status": s.status, "url": s.result_url,
                                               "error": (s.error or "")[:200] or None, "attempts": s.attempts}
                                              for s in steps]},
                             finished=wf.summary_sent_at is not None)
        if view:
            from app.services import realtime_bus

            realtime_bus.publish_chat(int(wf.user_id), {"type": "task_update", "task": TC.iter_payloads([view])[0]})
    except Exception:  # noqa: BLE001 - the log mirror never breaks the workflow
        logger.debug("workflow task mirror skipped", exc_info=True)


# ─────────────────────────── runner ───────────────────────────
def _default_dispatch(step: Dict[str, Any]) -> None:
    from app.aeos.bootstrap import get_platform
    from app.aeos.security import gateway

    from . import employee_mission as EM

    cfg = get_platform().repository.get(step["employee_id"])
    if cfg is None:
        record_step_result(step["id"], False, detail="الموظف لم يعد موجوداً", lease_token=step["token"])
        return
    payload = {**step["payload"], "workflow_lease_token": step["token"]}
    token = gateway.current.set(None)
    try:
        with gateway.execution(int(step["user_id"]), conversation=step.get("session_id") or ""):
            EM.dispatch_directed(cfg, payload, step["caps"], step["label"] or "حملة")
    finally:
        gateway.current.reset(token)


class WorkflowRunner:
    """Leader-elected ticker: reclaim → finalize due → claim and dispatch (bounded parallelism) + heartbeats."""

    def __init__(self, dispatch: Optional[Callable[[Dict[str, Any]], None]] = None, owner: Optional[str] = None,
                 lock=None) -> None:
        from app.aeos.runtime.durable_queue import DbLock

        self.dispatch = dispatch or _default_dispatch
        self.owner = owner or INSTANCE
        self.lock = lock or DbLock("aeos_workflows")
        self.tick_s = max(_int("WORKFLOW_TICK_SECONDS", 5), 1)
        self.parallel = max(_int("WORKFLOW_MAX_PARALLEL", 4), 1)
        self._running: Dict[str, threading.Thread] = {}
        self._mu = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def _run(self, step: Dict[str, Any]) -> None:
        try:
            self.dispatch(step)
        except Exception as exc:  # noqa: BLE001 - a dispatcher crash is a retryable step failure
            logger.exception("workflow step %s dispatch failed", step["id"])
            record_step_result(step["id"], False, detail=f"تعطّل التوجيه: {exc}"[:300], retryable=True,
                               lease_token=step["token"])
        finally:
            with self._mu:
                self._running.pop(step["id"], None)

    def tick(self, now: Optional[datetime] = None) -> Dict[str, int]:
        if self.lock.acquire(self.owner, self.tick_s * 4) is None:
            return {"leader": 0}
        with self._mu:
            alive = [sid for sid, t in self._running.items() if t.is_alive()]
        heartbeat(alive, self.owner)
        reclaimed = reclaim_stale(now)
        finalized = finalize_due(now)
        free = self.parallel - len(alive)
        started = 0
        if free > 0:
            for step in claim_due(self.owner, free, now):
                t = threading.Thread(target=self._run, args=(step,), daemon=True, name=f"wf-{step['id']}")
                with self._mu:
                    self._running[step["id"]] = t
                t.start()
                started += 1
        return {"leader": 1, "reclaimed": len(reclaimed), "finalized": finalized, "started": started}

    def _loop(self) -> None:
        logger.info("workflow runner started (%s)", self.owner)
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:  # noqa: BLE001
                logger.exception("workflow runner tick failed")
            self._wake.wait(self.tick_s)
            self._wake.clear()
        logger.info("workflow runner stopped")

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="AEOSWorkflowRunner")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        try:
            self.lock.release(self.owner)
        except Exception:  # noqa: BLE001
            pass

    def wake(self) -> None:
        self._wake.set()


_runner: Optional[WorkflowRunner] = None


def start() -> Optional[WorkflowRunner]:
    global _runner
    if os.getenv("WORKFLOW_RUNNER", "1").strip().lower() in ("0", "false", "no"):
        return None
    _runner = _runner or WorkflowRunner()
    _runner.start()
    return _runner


def stop() -> None:
    if _runner is not None:
        _runner.stop()


def kick() -> None:
    if _runner is not None:
        _runner.wake()
