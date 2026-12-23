"""
تقييم أداء الحساب من تفاعله الحقيقي على X — مؤشر النجاح الأساسي للتقييم والتعلّم (قرار المالك 2026-12-21).

كان تقييم الدورة ومنحنى التعلّم يُبنيان على جودة الكتابة كما يراها النقد (قواعد + نموذج)، ونجاح التنفيذ
(«نُفِّذ الفعل»). الآن: **منشور لقي تفاعلاً عالياً = أداء ممتاز**، بأرقامه المقروءة من صفحة الحساب نفسها
(``read_own_metrics`` ← سجل الأداء في ``strategy``): الانطباعات (المشاهدات) والإعجابات وإعادات النشر والردود.

المعادلة (قابلة للتفسير، بلا نموذج):
- لكل منشور «ناضج» (مرّ على نشره ``engagement_min_age_hours``، افتراضياً 6 ساعات — منشور عمره دقائق
  لم يأخذ فرصته بعد فلا يُعاقب) درجة التفاعل الموحّدة ``strategy.engagement_score``:
  إعجاب×1 + إعادة نشر×2 + رد×3 + حفظ×5 + مشاهدات/50.
- **مقابل خط الحساب نفسه** لا رقم مطلق (حساب بألف متابع لا يُقارن بحساب بمليون): متوسط منشورات النافذة
  الأخيرة (``engagement_window_days``، افتراضياً 7 أيام) ÷ وسيط منشوراته الأقدم.
  الدرجة = 6 + 4 × log2(النسبة) محصورة في [1، 10] ⇒ ضعف المعتاد = 10 (ممتاز)، المعتاد = 6، النصف = 2.
- بلا تاريخ كافٍ (أقل من 3 منشورات أقدم): معدل التفاعل نفسه (إعجاب+نشر+رد ÷ مشاهدات) بعتبات معروفة لـX.
- بلا منشورات ناضجة مقيسة: ``score=None`` («لا قياس كافٍ بعد») — لا درجة مخترعة.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from statistics import median
from typing import Any, Dict, List, Optional

#: معدل التفاعل ← درجة (حين لا يوجد خط أساس للحساب). عتبات X الشائعة: 1% جيد، 3%+ ممتاز
_RATE_BANDS = ((0.05, 9.5), (0.03, 8.5), (0.02, 7.5), (0.01, 6.5), (0.005, 5.0), (0.0, 3.0))
_MIN_BASELINE = 3


def label(score: Optional[float]) -> str:
    if score is None:
        return "لا قياس كافٍ بعد"
    return "ممتاز" if score >= 8.5 else "جيد" if score >= 7 else "متوسط" if score >= 5 else "ضعيف"


def _when(post: Dict[str, Any]) -> Optional[datetime]:
    for key in ("posted_at", "measured_at"):
        raw = str(post.get(key) or "").strip()
        if not raw:
            continue
        for parse in (lambda s: datetime.fromisoformat(s.replace("Z", "+00:00")),
                      lambda s: datetime.strptime(s, "%a %b %d %H:%M:%S %z %Y")):
            try:
                d = parse(raw)
                return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
            except ValueError:
                continue
    return None


def _n(post: Dict[str, Any], key: str) -> int:
    try:
        return int(post.get(key, 0) or 0)
    except (TypeError, ValueError):
        return 0


def mature_posts(config, now: Optional[datetime] = None, min_age_hours: Optional[float] = None) -> List[Dict[str, Any]]:
    """منشورات مقيسة مرّ على نشرها ما يكفي لتأخذ فرصتها (الأحدث أولاً)، مع ``_at`` و``_url``."""
    from .strategy import _ledger, engagement_score

    rules = getattr(config, "business_rules", None) or {}
    now = now or datetime.now(timezone.utc)
    age = float(rules.get("engagement_min_age_hours", 6) if min_age_hours is None else min_age_hours)
    out = []
    for url, p in ((_ledger(config).get("posts") or {}).items()):
        if not p.get("measured"):
            continue
        at = _when(p)
        if at is None or now - at < timedelta(hours=age):
            continue
        # الدرجة المخزّنة يكتبها update_metrics من المعادلة نفسها؛ تُحسب هنا فقط إن غابت
        eng = p.get("engagement")
        out.append({**p, "_url": url, "_at": at,
                    "engagement": int(eng) if isinstance(eng, (int, float)) else engagement_score(p)})
    out.sort(key=lambda p: p["_at"], reverse=True)
    return out


def _rate(posts: List[Dict[str, Any]]) -> Optional[float]:
    views = sum(_n(p, "views") for p in posts)
    if views <= 0:
        return None
    return sum(_n(p, "likes") + _n(p, "reposts") + _n(p, "replies") for p in posts) / views


def ratio_score(ratio: float) -> float:
    return round(max(1.0, min(10.0, 6.0 + 4.0 * math.log2(max(ratio, 1 / 64)))), 1)


def evaluate(config, now: Optional[datetime] = None) -> Dict[str, Any]:
    """{score 1..10|None, label, basis, window totals, vs_baseline, best_post, signature}."""
    rules = getattr(config, "business_rules", None) or {}
    now = now or datetime.now(timezone.utc)
    window = timedelta(days=float(rules.get("engagement_window_days", 7)))
    mature = mature_posts(config, now)
    recent = [p for p in mature if now - p["_at"] <= window]
    older = [p for p in mature if now - p["_at"] > window]
    out: Dict[str, Any] = {"score": None, "label": label(None), "basis": "none", "posts": len(recent),
                           "window_days": window.days, "maturing": 0}
    from .strategy import _ledger

    min_age = timedelta(hours=float(rules.get("engagement_min_age_hours", 6)))
    mature_urls = {p["_url"] for p in mature}
    for url, p in (_ledger(config).get("posts") or {}).items():
        at = _when(p)        # منشور حديث لم يأخذ فرصته بعد، أو لم يُقس بعد داخل النافذة
        if url not in mature_urls and at is not None and now - at <= window and (
                now - at < min_age or not p.get("measured")):
            out["maturing"] += 1
    if not recent:
        return out
    totals = {k: sum(_n(p, k) for p in recent) for k in ("views", "likes", "reposts", "replies")}
    rate = _rate(recent)
    best = max(recent, key=lambda p: p["engagement"])
    out.update(totals=totals, engagement_rate=round(rate, 4) if rate is not None else None,
               avg_engagement=round(sum(p["engagement"] for p in recent) / len(recent), 1),
               best_post={"url": best["_url"], "text": str(best.get("text") or "")[:140],
                          "format": best.get("format", ""), "pillar": best.get("pillar", ""),
                          **{k: _n(best, k) for k in ("views", "likes", "reposts", "replies")}},
               # تتغيّر فقط حين يصل قياس جديد: لا يُسجَّل الأداء نفسه في المنحنى مرتين
               signature="|".join(sorted(f"{p['_url']}@{p.get('measured_at', '')}" for p in recent)))
    base = [p["engagement"] for p in (older if len(older) >= _MIN_BASELINE else [])]
    base_med = median(base) if base else 0
    if base and base_med > 0:
        ratio = out["avg_engagement"] / base_med
        out.update(score=ratio_score(ratio), basis="vs_baseline", vs_baseline=round(ratio, 2),
                   baseline_median=round(base_med, 1), baseline_posts=len(base))
    elif rate is not None:
        out.update(score=next(s for floor, s in _RATE_BANDS if rate >= floor), basis="engagement_rate")
    out["label"] = label(out["score"])
    return out


def summary_line(ev: Dict[str, Any]) -> str:
    """سطر مقروء للمالك (رسالة الدورة والدرس)."""
    if not ev or ev.get("score") is None:
        extra = f" ({ev.get('maturing', 0)} منشور قيد النضج)" if ev and ev.get("maturing") else ""
        return "الأداء الحقيقي: لا قياس كافٍ بعد" + extra
    t = ev.get("totals") or {}
    line = (f"الأداء الحقيقي: {ev['score']}/10 — {ev['label']} "
            f"({t.get('views', 0)} انطباع، {t.get('likes', 0)} إعجاب، {t.get('reposts', 0)} إعادة نشر، "
            f"{t.get('replies', 0)} رد خلال {ev.get('window_days', 7)} أيام على {ev['posts']} منشور")
    if ev.get("basis") == "vs_baseline":
        line += f"؛ {ev['vs_baseline']}× من معدّل الحساب"
    elif ev.get("engagement_rate") is not None:
        line += f"؛ معدل التفاعل {ev['engagement_rate'] * 100:.1f}%"
    return line + ")"
