"""
مراحل AEOS الموحّدة (12 مرحلة تشغيلية) — تحقق من أن الدمج في مسار التنفيذ الفعلي لا في التقارير فقط.

    python verify_aeos_stages.py

1) المحرك يسجّل 12 مرحلة، وكل خطوة من الـ18 مرة واحدة، والترتيب يحترم الاعتمادات الموثّقة (STEP_DEPENDS).
2) المسارات: السريع يتخطى خطواته الاختيارية وتبقى الضرورية؛ الاعتيادي والمعمّق يشغّلان الكل.
3) نفاد الميزانية / الإلغاء: تتوقف الخطوات الباقية عدا الحفظ — حتى داخل مرحلة «الذاكرة والحفظ» نفسها.
4) تعطل خطوة (نموذج/أداة) لا يُسقط بقية خطوات مرحلتها ولا الدورة.
5) ضغط المهلة: الخطوات الاختيارية تُتخطى و``prepare`` الضروري يعمل (v2).
6) نقاط الاستعادة: نقطة لكل مرحلة موحّدة (12 لا 18)، وتسميات القديمة والجديدة معاً للاستئناف.
7) بوابات الفحص: الحارس قبل التنفيذ دائماً، ويُتخطى فقط بلا قرارات.
8) كتالوج المهارات: يُحلَّل مرة ضمن صلاحيته، ويُبطَل بتعديل ملف أو من اللوحة.
9) التكافؤ على الدورة الحقيقية (محاكاة): نفس النتائج والقرارات ونداءات النموذج بالتخطيطين.
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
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


from app.aeos.cognition import pipeline, stages  # noqa: E402
from app.aeos.cognition.cycle import CognitiveCycle  # noqa: E402
from app.aeos.runtime.budget import BudgetExceeded  # noqa: E402

OLD18 = ["observe", "topic_intel", "performance", "emotion", "analyze", "think", "strategy", "prioritize", "plan",
         "decide", "guard", "execute", "evaluate", "learn", "critique", "graph_memory", "support", "save"]

print("1) 12 مرحلة مسجّلة فعلاً، كل خطوة مرة واحدة، والترتيب يحترم الاعتمادات")
built = pipeline.build_phases(None, None, None, layout="unified")
names = [s.name for s in built]
steps = [n for s in built for n in s.step_names]
check("المحرك يسجّل 12 مرحلة موحّدة (كائنات Stage)", len(built) == 12
      and all(isinstance(s, stages.Stage) for s in built), names)
check("الخطوات الـ18 كلها موجودة مرة واحدة (لا حذف ولا تكرار)", sorted(steps) == sorted(OLD18), steps)
pos = {n: i for i, n in enumerate(steps)}
bad = [(step, dep) for step, deps in stages.STEP_DEPENDS.items() for dep in deps if pos[dep] > pos[step]]
check("كل اعتماد موثّق: المكتوب قبل قارئه", not bad, bad)
check("القرار ← الحارس ← التنفيذ مراحل منفصلة متتالية", names.index("decide") + 1 == names.index("guard")
      and names.index("guard") + 1 == names.index("execute"))
legacy = pipeline.build_phases(None, None, None, layout="legacy18")
check("التراجع legacy18: القائمة المسطّحة القديمة حرفياً", [p.name for p in legacy] == OLD18)
old_bad = [(s, d) for s, deps in stages.STEP_DEPENDS.items() for d in deps
           if OLD18.index(d) > OLD18.index(s)]
check("الترتيب القديم كان يكسر اعتماد التفكير على الأولويات والاستراتيجية (أُصلح بالدمج)",
      ("think", "prioritize") in old_bad and ("think", "strategy") in old_bad, old_bad)
os.environ["AEOS_PHASE_LAYOUT"] = "legacy18"
check("AEOS_PHASE_LAYOUT=legacy18 يعيد المسار القديم", len(pipeline.build_phases(None, None, None)) == 18)
os.environ.pop("AEOS_PHASE_LAYOUT", None)
check("الافتراضي unified", stages.layout() == "unified" and len(pipeline.build_phases(None, None, None)) == 12)


# ───────────── محاكاة خطوات: آليات المحرك (بلا قاعدة ولا نموذج) ─────────────
class Step:
    def __init__(self, name, log, fail=False, always=False, prepare=False):
        self.name, self._log, self._fail = name, log, fail
        if always:
            self.always_run = True
        if prepare:
            self.prepare = lambda ctx: log.append("prepare:" + name)

    def run(self, ctx):
        self._log.append(self.name)
        if self.name == "decide":
            ctx.scratch["decisions"] = ctx.scratch.get("_decisions", ["d"])
        if self._fail:
            raise RuntimeError(f"{self.name} down")


def fake_stages(log, fail=(), budget_at=None):
    def mk(n):
        return Step(n, log, fail=n in fail, always=n == "save", prepare=n == "emotion")
    real = stages.build_unified(None, None, None)
    return [stages.Stage(s.name, s.label, [mk(n) for n in s.step_names]) for s in real]


class Ctx:
    def __init__(self, route=None, payload=None, profile="v2"):
        self.config = SimpleNamespace(id="emp-st", business_rules={"cycle_profile": profile}, user_id=1,
                                      runtime_state=SimpleNamespace(counters={}, cycles_completed=0, flags={}))
        self.event = SimpleNamespace(type=SimpleNamespace(value="scheduler"), payload=payload or {}, source="")
        self.scratch = {"route": route} if route else {}
        self.cycle_id = "c1"
        self.points = []
        self.budget = None

    def checkpoint(self, kind, **data):
        self.points.append((kind, data.get("name"), data.get("total")))


def run(ctx, log, route=None, **kw):
    import app.aeos.cognition.route as R

    orig = R.choose
    R.choose = lambda c: route or {"route": "normal", "reason": "t"}
    try:
        return CognitiveCycle(fake_stages(log, **kw)).run(ctx)
    finally:
        R.choose = orig


print("2) المسارات السريع والاعتيادي والمعمّق")
log = []
rep = run(Ctx(), log, route={"route": "fast", "reason": "لا جديد"})
from app.aeos.cognition.route import FAST_SKIP  # noqa: E402

check("السريع: خطواته الاختيارية تُتخطى بسبب مسجّل", set(rep["phase_skips"]) == set(FAST_SKIP)
      and all("مسار سريع" in v for v in rep["phase_skips"].values()), rep["phase_skips"])
check("السريع: الضروري يعمل (رصد/تخطيط/قرار/حارس/تنفيذ/تقييم/حفظ)", {"observe", "plan", "decide", "guard", "execute",
      "evaluate", "learn", "support", "save"} <= set(log), log)
check("السريع: لا prepare للعاطفة (المسار السريع لا يقرأ الرسم)", "prepare:emotion" not in log)
for route in ({"route": "normal", "reason": "t"}, {"route": "deep", "reason": "t"}):
    log = []
    rep = run(Ctx(), log, route=route)
    check(f"{route['route']}: كل الخطوات الـ18 تعمل بترتيبها", log == steps and not rep["phase_skips"], log)
check("التقرير: 12 مرحلة بتوقيتها + الخطوات بأسمائها القديمة", rep["phase_layout"] == "unified"
      and list(rep["phase_groups_ms"]) == names and set(rep["phase_timings_ms"]) == set(OLD18)
      and rep["stages"]["memory_save"] == ["graph_memory", "save"])

print("3) نفاد الميزانية / الإلغاء: يتوقف الباقي عدا الحفظ")


class Budget:
    def __init__(self, stop_after):
        self.n, self.stop_after = 0, stop_after
        self.exhausted = ""

    def check(self):
        self.n += 1
        if self.n > self.stop_after:
            raise BudgetExceeded("llm_calls", "حد النداءات")

    def under_pressure(self):
        return False

    def remaining(self):
        return 100


log = []
ctx = Ctx()
ctx.budget = Budget(stop_after=OLD18.index("execute") + 1)   # يكتمل التنفيذ ثم تنفد
rep = run(ctx, log)
check("بعد النفاد: لا تقييم ولا تعلّم ولا نقد ولا ذاكرة معرفية، والحفظ يعمل",
      "save" in log and not {"evaluate", "learn", "critique", "graph_memory"} & set(log)
      and rep["stop_reason"].startswith("llm_calls"), (log, rep["stop_reason"]))
check("الذاكرة المعرفية تُتخطى داخل «الذاكرة والحفظ» نفسها والحفظ يكمل",
      "توقفت الدورة" in rep["phase_skips"].get("graph_memory", "") and "save" not in rep["phase_skips"])

print("4) تعطل نموذج/أداة في خطوة لا يُسقط بقية مرحلتها")
log = []
rep = run(Ctx(), log, fail=("evaluate", "think"))
check("تعطل التقييم: التعلّم والدعم في المرحلة نفسها يعملان", {"learn", "support"} <= set(log)
      and rep["phase_errors"] == ["think", "evaluate"], rep["phase_errors"])
check("تعطل التفكير: التخطيط في المرحلة نفسها يعمل", log.index("plan") > log.index("think"))

print("5) ضغط المهلة: الاختياري يُتخطى والضروري (prepare) يعمل")


class Pressure(Budget):
    def __init__(self):
        super().__init__(10 ** 6)

    def under_pressure(self):
        return True

    def remaining(self):
        return 12


log = []
ctx = Ctx()
ctx.budget = Pressure()
rep = run(ctx, log)
check("emotion/critique/graph_memory تُتخطى بسبب المهلة", {"emotion", "critique", "graph_memory"} == set(rep["phase_skips"])
      and all("المهلة" in v for v in rep["phase_skips"].values()), rep["phase_skips"])
check("prepare للعاطفة يعمل (حقائق الحسابات للقرار) والقرار والحارس والتنفيذ تعمل",
      "prepare:emotion" in log and {"decide", "guard", "execute", "save"} <= set(log), log)

print("6) نقاط الاستعادة: 12 لا 18، وتسميات القديم والجديد")
ctx = Ctx()
run(ctx, [])
check("نقطة استعادة لكل مرحلة موحّدة بأسمائها وإجمالي 12", [p[1] for p in ctx.points] == names
      and all(p[2] == 12 for p in ctx.points), ctx.points)
from app.services.task_checkpoints import PHASE_LABELS  # noqa: E402

check("تسميات المراحل القديمة (نقاط محفوظة قبل الدمج) والجديدة معروفة",
      all(n in PHASE_LABELS for n in OLD18 + names), [n for n in OLD18 + names if n not in PHASE_LABELS])

print("7) بوابة الحارس")
log = []
ctx = Ctx()
ctx.scratch["_decisions"] = []
rep = run(ctx, log)
check("بلا قرارات: الحارس يُتخطى بسببه والتنفيذ يعمل بعده (لا شيء ليُنفَّذ)",
      rep["phase_skips"].get("guard") == "لا قرارات لمراجعتها" and "execute" in log)
log = []
run(Ctx(), log)
check("بقرارات: الحارس يعمل قبل التنفيذ دائماً", log.index("guard") < log.index("execute"))

print("8) كتالوج المهارات: تحليل مرة ضمن الصلاحية، وإبطال فوري بالتعديل")
from app.aeos.skills import system_skills as SS  # noqa: E402

tmp = Path(tempfile.mkdtemp())
(tmp / "skills" / "alpha").mkdir(parents=True)
skill = tmp / "skills" / "alpha" / "SKILL.md"
skill.write_text("---\nname: alpha\ndescription: أ\n---\nنص\n", encoding="utf-8")
saved = (SS.SKILLS_DIR, SS.STATE_PATH, SS._CATALOG_TTL)
SS.SKILLS_DIR, SS.STATE_PATH, SS._CATALOG_TTL = tmp / "skills", tmp / "state.json", 60.0
SS._catalog_cache.clear()
parses = []
orig_parse = SS.parse
SS.parse = lambda text: parses.append(1) or orig_parse(text)
try:
    for _ in range(10):
        SS.list_skills()
    check("10 استدعاءات في الدورة ⇒ تحليل واحد", len(parses) == 1, len(parses))
    first = SS.list_skills()[0]
    first["resources"].append("x")
    check("النتيجة نسخة: تعديل المستدعي لا يلوّث الكاش", "x" not in SS.list_skills()[0]["resources"])
    time.sleep(0.01)
    skill.write_text("---\nname: alpha\ndescription: تغيّر الوصف\n---\nنص أطول\n", encoding="utf-8")
    check("تعديل SKILL.md يُبطل الكاش فوراً", SS.list_skills()[0]["description"] == "تغيّر الوصف")
    n = len(parses)
    SS._save_state({"skills": {"alpha": {"enabled": False}}})
    check("تفعيل/تعطيل من اللوحة يظهر فوراً", SS.list_skills()[0]["enabled"] is False and len(parses) == n + 1)
finally:
    SS.parse = orig_parse
    SS.SKILLS_DIR, SS.STATE_PATH, SS._CATALOG_TTL = saved
    SS._catalog_cache.clear()

print("9) التكافؤ على الدورة الحقيقية (محاكاة كاملة: قاعدة مؤقتة، نموذج وموصلات وهمية، بلا نشر حقيقي)")
sys.argv = [sys.argv[0]]
import scripts.cycle_replay as RP  # noqa: E402

if not os.environ.get("MOJ_TEST_DATABASE_URL"):
    from sqlalchemy.engine import make_url

    from app.db.database import SQLALCHEMY_DATABASE_URL
    os.environ["MOJ_TEST_DATABASE_URL"] = make_url(SQLALCHEMY_DATABASE_URL).set(
        database="postgres").render_as_string(hide_password=False)
os.environ["TOPIC_SEMANTIC"] = "0"
from app.aeos.employee import topic_intel  # noqa: E402

topic_intel.embedder_factory = lambda: None
from app.db.testing import use_temp_database  # noqa: E402

use_temp_database()
from scripts.security_fixture import setup  # noqa: E402

from app.aeos.security import gateway  # noqa: E402

gateway.current.reset(setup(RP.REPLAY_USER, create_db=False))
llm = RP.CountingLLM()
for scen in ("scheduled_normal", "directed_link", "source_down"):
    for prof in ("legacy", "v2"):
        out = {}
        for lay in ("legacy18", "unified"):
            os.environ["AEOS_PHASE_LAYOUT"] = lay
            sc = RP.SCENARIOS[scen]
            r = RP.run_once(RP.make_employee(prof, sc["counters"]), RP.TmpWorkspace(), sc, llm)
            out[lay] = r
        os.environ.pop("AEOS_PHASE_LAYOUT", None)
        a, b = out["legacy18"], out["unified"]
        same = (a["results"] == b["results"] and a["route"] == b["route"] and a["x_writes_simulated"]
                == b["x_writes_simulated"] and a["phase_errors"] == b["phase_errors"] == [])
        check(f"{scen}/{prof}: نفس النتائج والمسار والكتابات المحاكاة، بلا أخطاء مراحل", same,
              {"legacy18": a["results"], "unified": b["results"], "err": (a["phase_errors"], b["phase_errors"])})
        check(f"{scen}/{prof}: نداءات النموذج لم تزد ({a['llm_calls']} ← {b['llm_calls']})",
              b["llm_calls"] <= a["llm_calls"], (a["llm_calls"], b["llm_calls"]))
        check(f"{scen}/{prof}: 12 مرحلة ونقاط استعادة 12 (كانت 18)", b["stage_count"] == 12
              and b["phase_checkpoints"] == 12 and a["phase_checkpoints"] == 18, (b["stage_count"], b["phase_checkpoints"]))

print()
if FAILED:
    print(f"❌ {len(FAILED)} فحص فشل: {FAILED}")
    sys.exit(1)
print("✅ كل فحوص مراحل AEOS الموحّدة نجحت")
