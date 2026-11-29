"""
دورة حياة الذاكرة: **ماذا يتذكّر كل وكيل، وأين، ومتى يُمحى؟** — مرجع واحد فوق
أنظمة الذاكرة الثلاثة.

الأنظمة (كلها معزولة بمفتاح المالك):

| النظام | الجدول/المخزن | المفتاح | المحتوى |
|---|---|---|---|
| قصيرة المدى | ``agent_memories`` kind=summary | ``conv:<conversation_id>`` | ملخّص المحادثة المتدحرج |
| طويلة المدى | ``agent_memories`` | ``coordinator:<user_id>`` / ``employee:<id>`` | تفضيلات/تعليمات/حقائق/قرارات/دروس/أحداث |
| طبقات الدورة | ``employee_memories`` | ``employee_id`` | working/conversation/long_term/semantic/reflection |
| الرسم المعرفي | Graphiti/Neo4j | ``group_id`` = الموظف | حقائق زمنية عن الكيانات |

قاعدة المحو: حذف المالك يمحو كل ما يخصه في المعاملة نفسها — لا بيانات يتيمة
لمالك لم يعد موجوداً، ولا معرّف مُعاد استخدامه يرث ذاكرة غيره.
"""
from __future__ import annotations

import logging
import os
import time
from collections import Counter
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

logger = logging.getLogger("aeos.memory.lifecycle")


def _session():
    from app.db.database import SessionLocal

    return SessionLocal()


def _kinds(db, scope: str) -> Dict[str, int]:
    from app.db.models import AgentMemory

    return dict(Counter(k for (k,) in db.query(AgentMemory.kind).filter(
        AgentMemory.scope == scope, AgentMemory.status == "ACTIVE")))


def _statuses(db, scope: str) -> Dict[str, int]:
    from app.db.models import AgentMemory

    return dict(Counter(s for (s,) in db.query(AgentMemory.status).filter(AgentMemory.scope == scope)))


def employee_overview(cfg) -> Dict[str, Any]:
    """صورة واحدة لكل ذاكرة الموظف عبر الأنظمة كلها."""
    from app.db.models import EmployeeMemoryRecord

    from . import agent_memory as AM

    db = _session()
    try:
        layers = dict(Counter(layer for (layer,) in db.query(EmployeeMemoryRecord.layer)
                              .filter(EmployeeMemoryRecord.employee_id == cfg.id)))
        long_term = _kinds(db, AM.employee_scope(cfg.id))
        statuses = _statuses(db, AM.employee_scope(cfg.id))
    finally:
        db.close()
    graph: Dict[str, Any] = {}
    try:
        from ..bootstrap import get_platform

        graph = get_platform().graph_memory.stats(cfg.id) or {}
    except Exception:  # noqa: BLE001 - الرسم اختياري
        logger.debug("graph stats unavailable", exc_info=True)
    try:
        from . import graph_ingest

        graph = {**graph, "ingest": graph_ingest.counts(cfg.id)}
    except Exception:  # noqa: BLE001
        logger.debug("graph ingest counts unavailable", exc_info=True)
    return {
        "scope": AM.employee_scope(cfg.id),
        "long_term": {"total": sum(long_term.values()), "by_kind": long_term, "by_status": statuses},
        "cycle_layers": {"total": sum(layers.values()), "by_layer": layers},
        "graph": graph,
        "isolation": "يرى هذا الموظف ذاكرته فقط — لا ذاكرة زملائه ولا ذاكرة المنسّق.",
    }


def coordinator_overview(user_id: int) -> Dict[str, Any]:
    from app.db.models import AgentMemory, Conversation

    from . import agent_memory as AM

    db = _session()
    try:
        conv_ids = [c for (c,) in db.query(Conversation.id).filter(Conversation.user_id == user_id)]
        summaries = (db.query(AgentMemory).filter(
            AgentMemory.kind == "summary",
            AgentMemory.key.in_([AM._summary_key(c) for c in conv_ids] or ["-"])).count())
        long_term = _kinds(db, AM.coordinator_scope(user_id))
        statuses = _statuses(db, AM.coordinator_scope(user_id))
    finally:
        db.close()
    return {
        "scope": AM.coordinator_scope(user_id),
        "long_term": {"total": sum(long_term.values()), "by_kind": long_term, "by_status": statuses},
        "short_term": {"conversations": len(conv_ids), "summaries": summaries,
                       "recent_turns_window": AM.SHORT_TERM_TURNS},
        "isolation": "ذاكرة المنسّق لك وحدك ومربوطة بحسابك المسجّل دخوله.",
    }


def purge_user(user_id: int, db=None) -> Dict[str, int]:
    """قبل حذف مستخدم: موظفوه (بكل ذاكرتهم ورسمهم)، محادثاته وملخّصاتها، ذاكرة منسّقه،
    وسجلات حساباته. ملفات الكوكيز تبقى على القرص لكنها تصير بلا مالك (لا يراها إلا المشرف)."""
    from app.db.models import (AgentMemory, Conversation, Message, RealtimeOutbox, SocialAccount,
                               TaskCheckpoint, XAccount)

    from . import agent_memory as AM

    counts: Dict[str, int] = {}
    try:
        from ..bootstrap import get_platform

        plat = get_platform()
        mine = [c.id for c in plat.repository.list_all() if c.user_id == user_id]
        counts["employees"] = sum(1 for eid in mine if plat.delete_employee(eid))
    except Exception:  # noqa: BLE001
        logger.exception("purge_user: employee deletion failed for user %s", user_id)
        raise
    own = db is None
    db = db or _session()
    try:
        conv_ids = [c for (c,) in db.query(Conversation.id).filter(Conversation.user_id == user_id)]
        if conv_ids:
            counts["summaries"] = db.query(AgentMemory).filter(
                AgentMemory.kind == "summary",
                AgentMemory.key.in_([AM._summary_key(c) for c in conv_ids])).delete(
                synchronize_session=False)
            counts["messages"] = db.query(Message).filter(Message.conversation_id.in_(conv_ids)).delete(
                synchronize_session=False)
        counts["conversations"] = db.query(Conversation).filter(Conversation.user_id == user_id).delete(
            synchronize_session=False)
        counts["coordinator_memories"] = db.query(AgentMemory).filter(
            AgentMemory.scope == AM.coordinator_scope(user_id)).delete(synchronize_session=False)
        from .indexer import enqueue_scope_purge
        enqueue_scope_purge(db, AM.coordinator_scope(user_id))
        counts["social_accounts"] = db.query(SocialAccount).filter(
            SocialAccount.user_id == user_id).delete(synchronize_session=False)
        counts["x_accounts"] = db.query(XAccount).filter(XAccount.user_id == user_id).delete(
            synchronize_session=False)
        # نصوص طلبات الشات ورسائله المحفوظة للاستئناف تُحذف مع صاحبها
        for model in (TaskCheckpoint, RealtimeOutbox):
            counts[model.__tablename__] = db.query(model).filter(model.user_id == user_id).delete(
                synchronize_session=False)
        if own:
            db.commit()
        return counts
    except Exception:
        if own:
            db.rollback()
        raise
    finally:
        if own:
            db.close()


def _days(name: str, default: int) -> int:
    try:
        return max(int(os.getenv(name, str(default))), 0)
    except ValueError:
        return default


def sweep(db=None, now: Optional[datetime] = None) -> Dict[str, int]:
    """صيانة دورية على مستوى النظام (يشغّلها المجدول القائد): بلا principal لأنها لا تقرأ المحتوى.

    - ACTIVE انتهت مدته ⇒ ARCHIVED (لا يُسترجع، يبقى للمراجعة).
    - ARCHIVED من مصدر خارجي بعد ``MEMORY_ARCHIVE_RETENTION_DAYS`` ⇒ يُمحى.
    - DELETED (صف بلا محتوى) بعد ``MEMORY_TOMBSTONE_DAYS`` ⇒ يُمحى.
    - ذكريات مالك أو موظف أو محادثة لم تعد موجودة ⇒ DELETED.
    """
    from sqlalchemy import and_, or_

    from app.db.models import (AgentMemory, AIEmployee, Conversation, EmployeeMemoryRecord, GraphIngest,
                               MemoryOutbox, User)

    from . import provenance as P
    from .indexer import enqueue_many

    now = now or datetime.utcnow()
    own = db is None
    db = db or _session()
    counts: Dict[str, int] = {}
    try:
        for name, M in (("agent", AgentMemory), ("layer", EmployeeMemoryRecord)):
            q = db.query(M.id).filter(M.status == P.ACTIVE, M.expires_at.isnot(None), M.expires_at <= now)
            expired = [r[0] for r in (q.filter(M.layer != "working") if name == "layer" else q)]
            for i in range(0, len(expired), 500):
                db.query(M).filter(M.id.in_(expired[i:i + 500])).update(
                    {M.status: P.ARCHIVED, M.status_reason: "expired", M.updated_at: now}, synchronize_session=False)
            enqueue_many(db, name, expired, "delete")
            counts[f"{name}_archived"] = len(expired)
            counts[f"{name}_archive_purged"] = db.query(M).filter(
                M.status == P.ARCHIVED, M.trust_level == "external",
                M.updated_at < now - timedelta(days=_days("MEMORY_ARCHIVE_RETENTION_DAYS", 180))).delete(
                synchronize_session=False)
            counts[f"{name}_tombstones_purged"] = db.query(M).filter(
                M.status == P.DELETED,
                M.updated_at < now - timedelta(days=_days("MEMORY_TOMBSTONE_DAYS", 7))).delete(
                synchronize_session=False)
        started = datetime.utcnow()  # rows written after the owner snapshot below are never orphans
        users = {str(u) for (u,) in db.query(User.id)}
        emps = {e for (e,) in db.query(AIEmployee.id)}
        convs = {str(c) for (c,) in db.query(Conversation.id)}
        dead = []
        for mid, scope, kind, key in db.query(AgentMemory.id, AgentMemory.scope, AgentMemory.kind,
                                              AgentMemory.key).filter(AgentMemory.status != P.DELETED,
                                                                      AgentMemory.created_at < started):
            kind_, _, ident = scope.partition(":")
            if ((kind_ == "employee" and ident not in emps)
                    or (kind_ == "coordinator" and ident.isdigit() and ident not in users)
                    or (kind == "summary" and (key or "").startswith("conv:") and key[5:] not in convs)):
                dead.append(mid)
        counts["orphans_deleted"] = 0
        for i in range(0, len(dead), 500):
            counts["orphans_deleted"] += db.query(AgentMemory).filter(AgentMemory.id.in_(dead[i:i + 500])).update(
                {AgentMemory.status: P.DELETED, AgentMemory.status_reason: "owner no longer exists",
                 AgentMemory.content: "", AgentMemory.embedding: None, AgentMemory.extra_metadata: "{}",
                 AgentMemory.key: None, AgentMemory.updated_at: now}, synchronize_session=False)
        enqueue_many(db, "agent", dead, "delete")
        layer_orphans = db.query(EmployeeMemoryRecord).filter(
            EmployeeMemoryRecord.created_at < started, EmployeeMemoryRecord.employee_id.notin_(emps or {""}))
        enqueue_many(db, "layer", [r[0] for r in layer_orphans.with_entities(EmployeeMemoryRecord.id)], "delete")
        counts["layer_orphans_deleted"] = layer_orphans.delete(synchronize_session=False)
        counts["outbox_completed_purged"] = db.query(MemoryOutbox).filter(
            MemoryOutbox.status == "COMPLETED", MemoryOutbox.updated_at < now - timedelta(days=1)).delete(
            synchronize_session=False)
        counts["graph_episodes_purged"] = db.query(GraphIngest).filter(or_(
            and_(GraphIngest.status == "COMPLETED", GraphIngest.updated_at < now - timedelta(days=7)),
            and_(GraphIngest.status == "FAILED", GraphIngest.updated_at < now - timedelta(days=30)))).delete(
            synchronize_session=False)
        counts["working_expired_deleted"] = db.query(EmployeeMemoryRecord).filter(
            EmployeeMemoryRecord.layer == "working", EmployeeMemoryRecord.expires_at.isnot(None),
            EmployeeMemoryRecord.expires_at <= now).delete(synchronize_session=False)
        db.commit()
        return {k: v for k, v in counts.items() if v}
    except Exception:
        db.rollback()
        raise
    finally:
        if own:
            db.close()


_last_sweep = 0.0


def maybe_sweep() -> Optional[Dict[str, int]]:
    """``sweep`` مرة كل ``MEMORY_SWEEP_SECONDS`` (افتراضياً ساعة) لكل عملية؛ 0 يعطّلها."""
    global _last_sweep
    every = _days("MEMORY_SWEEP_SECONDS", 3600)
    if not every or time.monotonic() - _last_sweep < every:
        return None
    _last_sweep = time.monotonic()
    result = sweep()
    if result:
        logger.info("memory sweep: %s", result)
    return result


def orphan_report(db=None) -> Dict[str, int]:
    """بيانات بلا مالك موجود (للتشخيص وفحص التحقق)."""
    from app.db.models import AgentMemory, AIEmployee, Conversation, EmployeeMemoryRecord, User

    own = db is None
    db = db or _session()
    try:
        users = {u for (u,) in db.query(User.id)}
        emps = {e for (e,) in db.query(AIEmployee.id)}
        convs = {c for (c,) in db.query(Conversation.id)}
        out = Counter()
        for scope, kind, key in db.query(AgentMemory.scope, AgentMemory.kind, AgentMemory.key).filter(
                AgentMemory.status != "DELETED"):
            if scope.startswith("employee:") and scope[9:] not in emps:
                out["agent_memories_dead_employee"] += 1
            elif scope.startswith("coordinator:") and scope[12:].isdigit() and int(scope[12:]) not in users:
                out["agent_memories_dead_user"] += 1
            if kind == "summary" and (key or "").startswith("conv:") and key[5:].isdigit() \
                    and int(key[5:]) not in convs:
                out["summaries_dead_conversation"] += 1
        out["layer_memories_dead_employee"] = sum(
            1 for (e,) in db.query(EmployeeMemoryRecord.employee_id) if e not in emps)
        return dict(out)
    finally:
        if own:
            db.close()
