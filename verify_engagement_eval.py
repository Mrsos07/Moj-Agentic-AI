"""
التقييم والتعلّم من التفاعل الحقيقي (انطباعات/إعجابات/إعادات نشر/ردود) — قرار المالك 2026-12-21.

    python verify_engagement_eval.py

1) الدرجة نسبةً لمعدّل الحساب نفسه: ضعف المعتاد = ممتاز، المعتاد = متوسط-جيد، النصف = ضعيف.
2) المنشور الحديث (دون 6 ساعات) لا يُقيَّم؛ بلا قياس ⇒ لا درجة مخترعة.
3) حساب جديد بلا تاريخ: معدل التفاعل من المشاهدات.
4) التعلّم: الذراع الذي لقيت منشوراته تفاعلاً عالياً يصعد فوق ذراع ينجح تنفيذه بلا تفاعل.
5) منحنى الأداء = التفاعل، ويُسجَّل مرة لكل قياس جديد.
6) النقد: درجة الدورة = الأداء الحقيقي، والجودة ثانوية؛ تفاعل ضعيف ⇒ توجيه بما نجح فعلاً.
7) مرحلة التقييم تضع بُعد التفاعل في التقرير، والتعلّم يسجّله في الدرس.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

FAILED: list = []


def check(label, cond, detail=None):
    print(("  ✅ " if cond else "  ❌ ") + label + ("" if cond or detail is None else f"  — {str(detail)[:300]}"))
    if not cond:
        FAILED.append(label)


from app.aeos.cognition import critique as C  # noqa: E402
from app.aeos.cognition import learning as L  # noqa: E402
from app.aeos.employee import engagement_eval as E  # noqa: E402
from app.aeos.employee import strategy as S  # noqa: E402

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)


def cfg(rules=None):
    return SimpleNamespace(id="emp-eng", business_rules=rules or {}, account_username="acc",
                           runtime_state=SimpleNamespace(flags={}, cycles_completed=10, counters={}),
                           goals=[], persona=SimpleNamespace(interests=["الاقتصاد"]))


def add(c, url, hours_ago, likes=0, reposts=0, replies=0, views=0, arm="", fmt="", pillar=""):
    led = S._ledger(c)
    led["posts"][url] = {"seq": len(led["posts"]) + 1, "text": url, "arm": arm, "format": fmt, "pillar": pillar,
                         "posted_at": (NOW - timedelta(hours=hours_ago)).isoformat(), "measured": True,
                         "measured_at": NOW.isoformat(), "likes": likes, "reposts": reposts, "replies": replies,
                         "views": views}
    led["posts"][url]["engagement"] = S.engagement_score(led["posts"][url])


def history(c, n=6, likes=10, views=500):
    for i in range(n):                         # منشورات أقدم من النافذة = معدّل الحساب
        add(c, f"old{i}", 24 * 10 + i, likes=likes, reposts=2, replies=1, views=views)


print("1) الدرجة نسبةً لمعدّل الحساب نفسه")
c = cfg()
history(c)
base = S.engagement_score({"likes": 10, "reposts": 2, "replies": 1, "views": 500})
add(c, "hot", 30, likes=20, reposts=4, replies=2, views=1000)          # ضعف المعتاد
ev = E.evaluate(c, NOW)
check("ضعف معدّل الحساب ⇒ 10/10 ممتاز", ev["score"] == 10.0 and ev["label"] == "ممتاز"
      and ev["basis"] == "vs_baseline" and ev["vs_baseline"] == 2.0, ev)
check("المجاميع: انطباعات/إعجابات/إعادات نشر/ردود للنافذة", ev["totals"] == {"views": 1000, "likes": 20,
      "reposts": 4, "replies": 2} and ev["best_post"]["url"] == "hot", ev.get("totals"))
c = cfg()
history(c)
add(c, "normal", 30, likes=10, reposts=2, replies=1, views=500)
check("المعتاد ⇒ 6/10 (متوسط)", E.evaluate(c, NOW)["score"] == 6.0 and E.evaluate(c, NOW)["label"] == "متوسط")
c = cfg()
history(c)
add(c, "weak", 30, likes=5, reposts=1, replies=0, views=250)
ev = E.evaluate(c, NOW)
check("نصف المعتاد أو أقل ⇒ ضعيف", ev["score"] <= 3 and ev["label"] == "ضعيف", ev)

print("2) النضج وغياب القياس")
c = cfg()
history(c)
add(c, "fresh", 1, likes=0, views=10)
ev = E.evaluate(c, NOW)
check("منشور عمره ساعة لا يُقيَّم ولا يُعاقب (قيد النضج)", ev["score"] is None and ev["maturing"] == 1, ev)
check("بلا منشورات مقيسة ⇒ لا درجة مخترعة", E.evaluate(cfg(), NOW)["score"] is None)

print("3) حساب جديد بلا تاريخ: معدل التفاعل")
c = cfg()
add(c, "a", 30, likes=40, reposts=5, replies=5, views=1000)            # 5%
ev = E.evaluate(c, NOW)
check("معدل 5% ⇒ ممتاز (9.5)", ev["basis"] == "engagement_rate" and ev["score"] == 9.5, ev)
c = cfg()
add(c, "a", 30, likes=1, views=1000)                                   # 0.1%
check("معدل 0.1% ⇒ ضعيف", E.evaluate(c, NOW)["label"] == "ضعيف")

print("4) التعلّم: التفاعل الحقيقي يهيمن على نجاح التنفيذ")
c = cfg()
history(c)
for i in range(3):
    add(c, f"g{i}", 30 + i, likes=40, reposts=8, replies=6, views=2000, arm="publish_content|good")
    add(c, f"b{i}", 30 + i, likes=0, reposts=0, replies=0, views=40, arm="publish_content|bad")
st = L.state(c)
for arm in ("publish_content|good", "publish_content|bad"):
    st["arms"][arm] = {"ok": 6, "fail": 0, "rej": 0, "streak_rej": 0, "strikes": 0, "suppressed_until": 0,
                       "last_cycle": 0, "reasons": []}
import app.aeos.employee.engagement_eval as _E  # noqa: E402

_orig_mature = _E.mature_posts
_E.mature_posts = lambda config, now=None, min_age_hours=None: _orig_mature(config, NOW, min_age_hours)
try:
    vg, mg = L.value(c, "publish_content|good")
    vb, mb = L.value(c, "publish_content|bad")
finally:
    _E.mature_posts = _orig_mature
check("نفس نجاح التنفيذ (6/6) ⇒ ذراع التفاعل العالي أعلى بفارق واضح", vg > vb + 0.2, (vg, vb))
check("ذراع بلا تفاعل يهبط تحت الصفر رغم نجاح تنفيذه", vb < 0, (vb, mb))
check("وزن التفاعل 65% متى قيس", L.ENGAGEMENT_WEIGHT == 0.65 and mg["measured_posts"] == 3)

print("5) منحنى الأداء = التفاعل، مرة لكل قياس جديد")
c = cfg()
history(c)
add(c, "hot", 30, likes=20, reposts=4, replies=2, views=1000)
ev = E.evaluate(c, NOW)
r1 = L.record_engagement(c, ev)
r2 = L.record_engagement(c, ev)
check("القياس نفسه لا يُسجَّل مرتين", r1["recorded"] and not r2["recorded"] and L.state(c)["scores"] == [10.0])
S._ledger(c)["posts"]["hot"]["measured_at"] = (NOW + timedelta(hours=3)).isoformat()
check("قياس جديد ⇒ نقطة جديدة", L.record_engagement(c, E.evaluate(c, NOW))["recorded"])
check("بلا قياس ⇒ لا نقطة", not L.record_engagement(c, {"score": None})["recorded"])

print("6) النقد: درجة الدورة = الأداء الحقيقي، والجودة ثانوية")
crit = C.finalize_score({"score": 3.0, "strengths": []}, {"engagement_eval": {"score": 9.0, "label": "ممتاز",
                                                                               "best_post": {"format": "thread"}}})
check("تفاعل ممتاز ⇒ الدرجة 9 رغم جودة كتابة 3 (والجودة محفوظة منفصلة)",
      crit["score"] == 9.0 and crit["quality_score"] == 3.0 and crit["score_basis"] == "engagement"
      and "تفاعل ممتاز" in crit["strengths"][0], crit)
crit = C.finalize_score({"score": 7.0}, {"engagement_eval": {"score": None}})
check("بلا قياس ⇒ درجة الجودة وحدها ومُعلَّمة أنها ليست أداءً حقيقياً", crit["score"] == 7.0
      and crit["score_basis"] == "quality")
base_f = {"guard_rejection_rate": 0, "guard_reviewed": 0, "failure_rate": 0, "actions": 0, "idle": False,
          "published_count": 0, "hashtags": 0, "truncated_ending": False, "shortest_part": 0,
          "topic_repetition": 0, "mentions_seen": 0, "mention_replies": 0, "plan_followed": True,
          "engagement_trend": {"direction": "down", "previous_avg": 9, "recent_avg": 3}, "graph_facts_used": 0,
          "engagement_eval": {"score": 2.0, "basis": "vs_baseline", "vs_baseline": 0.5,
                              "best_post": {"format": "thread", "pillar": "النفط"}}}
keys = {i["key"]: i for i in C._rule_based_issues(base_f)}
check("تفاعل ضعيف ⇒ توجيه يكرّر ما نجح فعلاً (الصيغة والمحور الأنجح)", "low_engagement" in keys
      and "thread" in keys["low_engagement"]["directive"] and "النفط" in keys["low_engagement"]["directive"], keys)
check("لا تكرار مع «التفاعل هابط» (توجيه واحد للمشكلة نفسها)", "engagement_down" not in keys)

print("7) مرحلة التقييم والتعلّم")
from app.aeos.cognition.phases import EvaluatePhase, LearnPhase  # noqa: E402

c = cfg()
history(c)
add(c, "hot", 30, likes=20, reposts=4, replies=2, views=1000)
_E.mature_posts = lambda config, now=None, min_age_hours=None: _orig_mature(config, NOW, min_age_hours)
_orig_eval = _E.evaluate
_E.evaluate = lambda config, now=None: _orig_eval(config, NOW)
try:
    mem = SimpleNamespace(recall=lambda *a, **k: [], learn=lambda *a, **k: None)
    ctx = SimpleNamespace(config=c, scratch={"execution_results": []}, memory=mem,
                          event=SimpleNamespace(type=SimpleNamespace(value="scheduler")))
    EvaluatePhase().run(ctx)
    LearnPhase().run(ctx)
finally:
    _E.mature_posts, _E.evaluate = _orig_mature, _orig_eval
ev = ctx.scratch["evaluation"]["engagement"]
check("التقرير يحمل بُعد التفاعل الحقيقي (الأساس)", ev["score"] == 10.0 and ev["label"] == "ممتاز", ev)
check("الدرس يذكر الأداء الحقيقي بأرقامه، والمنحنى سُجّل", "الأداء الحقيقي: 10.0/10" in ctx.scratch["lesson"]
      and "1000 انطباع" in ctx.scratch["lesson"] and ctx.scratch["performance_curve"]["recorded"],
      ctx.scratch["lesson"])

print()
if FAILED:
    print(f"❌ {len(FAILED)} فحص فشل: {FAILED}")
    sys.exit(1)
print("✅ كل فحوص التقييم من التفاعل الحقيقي نجحت")
