"""
تقدّم الأهداف من القياس الفعلي فقط — لا من نجاح التنفيذ.

كان ``EvaluatePhase`` يضيف ``0.02 × عدد النجاحات`` لكل هدف معلّق: إعجاب ناجح يرفع «نمو الجمهور»
و«النشر» معاً، والتقدّم يتراكم بلا أي قياس. الآن:

1. كل فعل نجح يُربط بالأهداف التي يقيسها فعلاً (``link``) ويُسجَّل «بانتظار القياس» مع نافذة قياس.
2. التقدّم يتحدّث فقط عندما يصل قياس حقيقي للمنشور نفسه (سجل الأداء بعد ``read_own_metrics``).
3. مساهمة كل منشور تُحفظ بمفتاحه وتُستبدل عند إعادة القياس — وصول القياس مرتين لا يضاعف التقدم.
4. بلا قياس يبقى العنصر «بانتظار القياس» حتى تنتهي نافذته فيُغلق بلا أثر.

الحالة في ``runtime_state.flags["goal_progress"]`` (محدودة الحجم).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional

_KEY = "goal_progress"
_MAX_PENDING = 60
_WINDOW_HOURS = 72

#: نوع الهدف ← كلمات دالة. «posting» أولاً: «انشر منشوراً يومياً» هدف نشر لا نمو.
KIND_KEYWORDS = {
    "posting": ("نشر", "منشور", "تغريد", "post", "tweet", "content", "محتوى", "ثريد", "thread"),
    "followers": ("follower", "متابع", "جمهور", "audience", "grow", "نمو"),
    "engagement": ("engage", "تفاعل", "رد", "reply", "نقاش", "community", "مجتمع"),
    "reach": ("reach", "وصول", "impression", "انطباع", "مشاهد", "views", "viral", "انتشار"),
}

#: ما يقيسه كل نوع، والأفعال التي يُنسب قياسها إليه. الإعجاب والمتابعة وإعادة النشر لا تُنسب لأي
#: هدف: لا قياس لأثرها على حسابنا (المتابعون يُقاسون بعدّاد الحساب لا بفعل بعينه).
KIND_METRIC = {
    "posting": ("posts", {"publish_content", "publish_thread"}),
    "engagement": ("engagement", {"publish_content", "publish_thread", "quote_post", "reply_to_user"}),
    "reach": ("views", {"publish_content", "publish_thread", "quote_post"}),
    "followers": ("followers", set()),
}


def goal_kind(goal) -> str:
    hay = f"{getattr(goal, 'description', '')} {getattr(goal, 'metric', '')}".lower()
    metric = str(getattr(goal, "metric", "") or "").lower()
    for kind, words in KIND_KEYWORDS.items():   # المقياس الصريح يسبق الوصف
        if metric and any(w in metric for w in words):
            return kind
    for kind, words in KIND_KEYWORDS.items():
        if any(w in hay for w in words):
            return kind
    return ""


def link(goal, capability: str) -> Optional[str]:
    """مقياس الهدف الذي يُنسب إليه هذا الفعل، أو None (لا ربط ⇒ لا أثر على التقدّم)."""
    metric, caps = KIND_METRIC.get(goal_kind(goal), ("", set()))
    return metric if capability in caps else None


def _state(config) -> Dict[str, Any]:
    flags = config.runtime_state.flags
    st = flags.get(_KEY)
    if not isinstance(st, dict):
        st = {"pending": [], "goals": {}}
        flags[_KEY] = st
    st.setdefault("pending", [])
    st.setdefault("goals", {})
    return st


def _active(config) -> List[Any]:
    return [g for g in config.goals if g.status.value in ("pending", "in_progress")]


def record_executions(config, results: Iterable[Dict[str, Any]], now: Optional[datetime] = None) -> int:
    """سجّل الأفعال الناجحة المربوطة بهدف كـ«بانتظار القياس». يعيد عدد العناصر الجديدة."""
    now = now or datetime.now(timezone.utc)
    st = _state(config)
    known = {(p["action_id"], p["goal"]) for p in st["pending"]}
    added = 0
    for r in results or []:
        if not r.get("success") or r.get("status") == "skipped":
            continue
        out = r.get("output") if isinstance(r.get("output"), dict) else {}
        url = str(out.get("tweet_url") or out.get("url") or "").strip()
        for g in _active(config):
            metric = link(g, r.get("capability") or "")
            key = (str(r.get("action_id") or url), g.id)
            if not metric or not url or key in known:
                continue
            st["pending"].append({
                "action_id": key[0], "goal": g.id, "metric": metric, "url": url,
                "capability": r.get("capability"), "at": now.isoformat(timespec="seconds"),
                "window_end": (now + timedelta(hours=_WINDOW_HOURS)).isoformat(timespec="seconds"),
                "status": "pending_measurement"})
            known.add(key)
            added += 1
    st["pending"] = st["pending"][-_MAX_PENDING:]
    return added


def _value(metric: str, post: Dict[str, Any]) -> float:
    if metric == "posts":
        return 1.0
    if metric == "views":
        return float(post.get("views", 0) or 0)
    return float(post.get("engagement", 0) or 0)


def apply_measurements(config, now: Optional[datetime] = None) -> Dict[str, int]:
    """اربط القياسات الواصلة (سجل الأداء) بالعناصر المنتظرة وحدّث التقدّم. آمن عند التكرار."""
    from .strategy import _ledger

    now = now or datetime.now(timezone.utc)
    st = _state(config)
    posts = _ledger(config).get("posts") or {}
    goals = {g.id: g for g in config.goals}
    measured = expired = 0
    for p in st["pending"]:
        if p.get("status") == "closed":
            continue
        post = posts.get(p["url"])
        if post and post.get("measured"):
            gstate = st["goals"].setdefault(p["goal"], {"contrib": {}})
            gstate["contrib"][p["url"]] = _value(p["metric"], post)   # استبدال لا إضافة
            p["status"] = "measured"
            p["measured_at"] = str(post.get("measured_at") or now.isoformat(timespec="seconds"))
            measured += 1
        elif p.get("status") == "pending_measurement" and p["window_end"] < now.isoformat(timespec="seconds"):
            p["status"] = "closed"          # انتهت نافذة القياس بلا قياس: لا أثر
            expired += 1
    for gid, gstate in st["goals"].items():
        g = goals.get(gid)
        if g is None or g.status.value not in ("pending", "in_progress"):
            continue
        total = sum(gstate.get("contrib", {}).values())
        gstate["measured_total"] = total
        try:
            target = float(g.target) if g.target not in (None, "") else 0.0
        except (TypeError, ValueError):
            target = 0.0
        if target > 0:                      # بلا هدف رقمي لا نخترع نسبة: يبقى المجموع المقيس فقط
            g.progress = round(min(1.0, total / target), 4)
            if total and g.status.value == "pending":
                from .models import GoalStatus

                g.status = GoalStatus.IN_PROGRESS
    return {"measured": measured, "expired": expired,
            "pending": sum(1 for p in st["pending"] if p.get("status") == "pending_measurement")}
