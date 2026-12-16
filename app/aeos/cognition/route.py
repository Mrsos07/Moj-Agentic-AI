"""
مسار الدورة بقواعد محلية (بلا نموذج لغوي) — يُقرَّر قبل أي رصد مكلف.

``AEOS_CYCLE_PROFILE``: ``legacy`` (الافتراضي، السلوك السابق حرفياً) أو ``v2`` (المسار المختار + إعادة
الاستخدام). يمكن طرحه لموظف بعينه عبر ``business_rules["cycle_profile"]`` قبل تعميمه، والتراجع
بإعادة القيمة إلى legacy (إصلاحات السلامة في الدفعة الأولى تبقى في الحالتين).

- **سريع**: فحص دوري لا جديد فيه — كل الحصص اليومية مستنفدة، لقطة رصد صالحة بلا منشنات، لا أمر
  مباشر ولا استئناف ولا قياس مستحق ولا مهارة مخصّصة. ⇒ لا مسح ولا تفكير ولا نقد لغوي؛ يبقى
  التخطيط والقرار والحارس والتنفيذ والتقييم والحفظ كما هي (لا يتخطى أي مسار صلاحية أو منعاً للتكرار).
- **معمّق**: خبر حساس أو ادعاء رقمي أو رابط مصدر صريح أو طلب تحقق ⇒ دليلان مستقلان قبل الكتابة،
  وإلا يُؤجَّل الادعاء.
- **اعتيادي**: ما سواهما (المسار الكامل).
"""
from __future__ import annotations

import os
import re
from typing import TYPE_CHECKING, Any, Dict

if TYPE_CHECKING:  # pragma: no cover
    from .context import ExecutionContext

PROFILES = ("legacy", "v2")
FAST, NORMAL, DEEP = "fast", "normal", "deep"

#: مراحل لا تعمل في المسار السريع (تُسجَّل بسببها في phase_skips). الرصد يستعيد اللقطة فقط.
FAST_SKIP = frozenset({"topic_intel", "emotion", "think", "strategy", "critique", "graph_memory"})

_SENSITIVE = re.compile(r"(عاجل|وفاة|اغتيال|انفجار|هجوم|زلزال|breaking|killed|attack|\d+(?:[.,]\d+)?\s*%|"
                        r"مليار|مليون|billion|million)", re.I)


def profile(config=None) -> str:
    rule = str(((getattr(config, "business_rules", None) or {}).get("cycle_profile") or "")).strip().lower()
    value = rule or os.getenv("AEOS_CYCLE_PROFILE", "legacy").strip().lower()
    return value if value in PROFILES else "legacy"


def is_v2(context: "ExecutionContext") -> bool:
    return profile(getattr(context, "config", None)) == "v2"


def _budgets_exhausted(config) -> str:
    """"" إن بقي شيء يمكن فعله اليوم، وإلا سبب الاستنفاد."""
    from ..decision.engine import ENGAGEMENT_BUDGETS

    rules = config.business_rules or {}
    counters = config.runtime_state.counters
    target = int(rules.get("daily_post_target", 1))
    if target > 0 and int(counters.get("posts_today", 0)) < min(target, int(rules.get("max_posts_per_day", 999))):
        return ""
    for counter_key, rule_key, default in ENGAGEMENT_BUDGETS.values():
        t = int(rules.get(rule_key, default))
        if t > 0 and int(counters.get(counter_key, 0)) < t:
            return ""
    return "الحصص اليومية للنشر والتفاعل مستنفدة"


def choose(context: "ExecutionContext") -> Dict[str, Any]:
    """{"route", "reason"} — السبب مسجّل دائماً، وكذلك سبب تجاوز السريع إن لم يُختر."""
    cfg = context.config
    event = context.event
    payload = event.payload or {}
    rules = cfg.business_rules or {}
    text = " ".join(str(payload.get(k) or "") for k in ("directed_topic", "directed_mission", "text"))
    if payload.get("deep") or payload.get("verify") or payload.get("url") or payload.get("link") \
            or (text and _SENSITIVE.search(text)):
        return {"route": DEEP, "reason": "أمر بمصدر صريح أو ادعاء حساس/رقمي ⇒ تحقق من دليلين مستقلين"}
    blockers = []
    if event.type.value not in ("scheduler", "time_trigger"):
        blockers.append(f"حدث {event.type.value}")
    if payload:
        blockers.append("أمر مباشر/حمولة في الحدث")
    if str(getattr(event, "source", "") or "") not in ("", "scheduler"):
        blockers.append("استئناف أو أمر معلّق")
    if context.scratch.get("resume_skip"):
        blockers.append("استئناف مهمة")
    if rules.get("custom_skills"):
        blockers.append("مهارات مخصّصة قد تكون مستحقة")
    try:
        from ..employee import strategy

        every = int(rules.get("metrics_read_every_minutes", 180))
        if every > 0 and strategy.minutes_since_metrics_read(cfg) >= every:
            blockers.append("قياس الأداء مستحق")
    except Exception:  # noqa: BLE001
        blockers.append("تعذّر فحص القياس المستحق")
    exhausted = _budgets_exhausted(cfg)
    if not exhausted:
        blockers.append("حصص يومية متبقية")
    if not blockers:
        from .signal_cache import load_snapshot, snapshot_has_signals

        ttl = int(rules.get("observation_cache_minutes", 60))
        snap, age = load_snapshot(context.workspace) if ttl > 0 else (None, 0.0)
        if not (snap and age < ttl and snapshot_has_signals(snap)):
            blockers.append("لا لقطة رصد صالحة")
        elif (snap.get("scratch") or {}).get("mentions"):
            blockers.append("منشنات في اللقطة تحتاج فحصاً")
    if blockers:
        return {"route": NORMAL, "reason": "مسار اعتيادي", "fast_blocked_by": blockers}
    return {"route": FAST, "reason": f"فحص دوري بلا جديد: {exhausted}، لقطة رصد صالحة، لا أوامر ولا قياس مستحق"}
