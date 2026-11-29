"""
تحقّق المرحلة 3 من الذاكرة الموحدة: تتبّع إدخال Graphiti، الذاكرة العاملة الدائمة، Context Builder
بميزانيات، والواجهة الموحدة مع الاسترجاع الواعي بالرسم. رسم وتضمينات مزيّفة، بلا شبكة.

    MOJ_TEST_DATABASE_URL=postgresql+psycopg2://…/postgres .\\venv\\Scripts\\python.exe verify_memory_context.py
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta
from types import SimpleNamespace

os.environ.setdefault("PYTHONUTF8", "1")
os.environ["GRAPH_INGEST_MAX_ATTEMPTS"] = "2"
sys.stdout.reconfigure(encoding="utf-8")

from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.db.testing import bind_app, temp_database  # noqa: E402
from app.db import models as DBM  # noqa: E402
from app.aeos.employee import topic_intel  # noqa: E402
from app.aeos.memory import agent_memory as AM, graph_ingest as GI, lifecycle  # noqa: E402
from app.aeos.memory import context_builder as CB  # noqa: E402
from app.aeos.memory.api import MemoryAPI  # noqa: E402
from app.aeos.memory.base import MemoryLayerType  # noqa: E402
from app.aeos.memory.manager import MemoryManager  # noqa: E402
from app.aeos.security import gateway  # noqa: E402

FAILED = []


def check(name, cond, detail=""):
    print(("  ✅ " if cond else "  ❌ ") + name + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILED.append(name)


def fake_embed(texts):
    out = []
    for t in texts:
        v = [0.01] * 12
        for cue, ax in {"نفط": 0, "قهوة": 1, "رياض": 2, "جمهور": 3}.items():
            if cue in t:
                v[ax] += 3.0
        v[4 + sum(map(ord, t)) % 8] += 0.3
        out.append(v)
    return out


fake_embed.model = "fake-ctx"
topic_intel.embedder_factory = lambda: fake_embed

engine = temp_database()
Session = sessionmaker(bind=engine)
bind_app(engine)
AM._session = Session
from scripts.security_fixture import reviewed_fixture_actions, setup  # noqa: E402

with Session() as _db:
    _db.add(DBM.User(id=12, email="owner12@example.com", password_hash="fixture"))
    _db.flush()
    _db.add(DBM.AIEmployee(id="e12", user_id=12, account_username="other"))
    _db.commit()
token = setup(11, [("e11", "noor"), ("e11b", "sami")], create_db=False)
reviewed_fixture_actions(11, {"memory.delete"}).start()


class FakeGraph:
    available = True

    def __init__(self):
        self.calls, self.mode, self.principals, self.facts = [], ["completed"], [], {}

    def ingest_sync(self, employee_id, payload, name="cycle", source_description="", timeout=0):
        p = gateway.current.get()
        self.principals.append((p.user_id, p.agent))
        gateway.owner(employee_id)
        self.calls.append((employee_id, name))
        mode = self.mode.pop(0) if len(self.mode) > 1 else self.mode[0]
        if mode == "raise":
            raise RuntimeError("LLM extraction timed out")
        return {"status": mode}

    def search_facts(self, employee_id, queries, limit=10, include_recent=True):
        gateway.owner(employee_id)
        self.calls.append((employee_id, "search"))
        return self.facts.get(employee_id, [])


graph = FakeGraph()

print("1) إدخال Graphiti مُتتبَّع")
gid = GI.submit("e11", {"الإجراءات": ["نشر عن النفط"]}, name="cycle-1")
check("الطلب يُحفظ PENDING ولا يُعدّ نجاحاً", GI.status(gid)["status"] == "PENDING")
check("الحلقة نفسها مرتين ⇒ قيد واحد", GI.submit("e11", {"الإجراءات": ["نشر عن النفط"]}, name="cycle-1b") == gid)
w = GI.GraphIngestWorker(graph)
check("العامل يؤكد الاستخراج ⇒ COMPLETED بنتيجته", w.run_once() == "COMPLETED"
      and GI.status(gid)["status"] == "COMPLETED" and GI.status(gid)["outcome"] == "completed")
check("العامل يربط هوية مالك الحلقة لا هوية العملية", graph.principals[-1] == (11, "e11"), graph.principals)

g2 = GI.submit("e11", "حلقة ستفشل", name="cycle-2")
graph.mode = ["raise"]
check("فشل الاستخراج ⇒ تعاد المحاولة لاحقاً (PENDING + خطأ + مهلة)", w.run_once() == "PENDING"
      and GI.status(g2)["attempts"] == 1 and "timed out" in GI.status(g2)["last_error"])
with Session() as db:
    db.query(DBM.GraphIngest).filter_by(id=g2).update({"available_at": datetime.utcnow()})
    db.commit()
w.run_once()
check("بعد آخر محاولة ⇒ FAILED (لا نجاح وهمي)", GI.status(g2)["status"] == "FAILED")
graph.mode = ["completed"]
check("إعادة الفاشل يدوياً ثم ينجح", GI.retry_failed("e11") == 1 and w.run_once() == "COMPLETED"
      and GI.status(g2)["status"] == "COMPLETED")

g3 = GI.submit("e11", "حلقة أثناء تعطّل الرسم", name="cycle-3")
graph.mode = ["unavailable"]
check("الرسم غير متاح ⇒ تبقى PENDING بلا حرق محاولات", w.run_once() == "unavailable"
      and GI.status(g3)["status"] == "PENDING" and GI.status(g3)["attempts"] == 0)
graph.mode = ["duplicate"]
w.run_once()
check("Graphiti يبلّغ تكراراً ⇒ COMPLETED بنتيجة duplicate", GI.status(g3)["outcome"] == "duplicate")
try:
    GI.submit("e12", "حلقة لموظف مالك آخر")
    check("لا إدخال لحلقة موظف لا يملكه الطالب", False)
except PermissionError:
    check("لا إدخال لحلقة موظف لا يملكه الطالب", True)
check("العدّادات لكل موظف", GI.counts("e11") == {"COMPLETED": 3})

from app.aeos.cognition.phases import GraphMemoryPhase  # noqa: E402

ctx = SimpleNamespace(config=SimpleNamespace(id="e11", user_id=11, platform="x", account_username="noor",
                                             persona=SimpleNamespace(display_name="نور"),
                                             runtime_state=SimpleNamespace(cycles_completed=7)),
                      cycle_id="c-77", scratch={"execution_results": [], "lesson": "درس الدورة"})
try:
    GraphMemoryPhase(graph).run(ctx)
except Exception as exc:  # noqa: BLE001
    ctx.scratch["phase_error"] = repr(exc)
check("مرحلة الرسم تضع الحلقة في الطابور وتعلّمها pending",
      ctx.scratch.get("graph_ingested") == "pending" and GI.status(ctx.scratch.get("graph_ingest_id"))["status"] == "PENDING",
      ctx.scratch.get("phase_error") or ctx.scratch.get("graph_ingested"))

print("2) الذاكرة العاملة في PostgreSQL لا في RAM")
worker_a, worker_b = MemoryManager(), MemoryManager()
worker_a.remember("e11", MemoryLayerType.WORKING, "مسودة منشور عن النفط قيد التنفيذ", importance=1)
seen = worker_b.recall("e11", MemoryLayerType.WORKING, limit=5)
check("عامل آخر (عملية أخرى) يرى سياق الدورة نفسه", any("مسودة منشور" in r.content for r in seen))
with Session() as db:
    row = db.query(DBM.EmployeeMemoryRecord).filter_by(employee_id="e11", layer="working").one()
check("لها مدة صلاحية قصيرة (≈24 ساعة)", row.expires_at and timedelta(hours=23) < row.expires_at - datetime.utcnow()
      <= timedelta(hours=24, minutes=1))
lifecycle.sweep(now=datetime.utcnow() + timedelta(hours=25))
with Session() as db:
    left = db.query(DBM.EmployeeMemoryRecord).filter_by(employee_id="e11", layer="working").count()
check("المنتهية تُحذف في الصيانة (لا تُؤرشف)", left == 0)
worker_a.remember("e11", MemoryLayerType.WORKING, "سياق دورة ثانية", importance=1)
worker_b.clear_working("e11")
check("إنهاء الدورة يمسحها من كل العمال", worker_a.recall("e11", MemoryLayerType.WORKING) == [])

print("3) Context Builder بميزانيات")
big = CB.Section("rel", "ذكريات:", 60)
for i in range(30):
    big.add(f"- ذكرى رقم {i} بند{i} وصف{i} مثال{i} عنصر{i}", score=i / 30)
owner = CB.Section("owner", "تعليمات المالك:", 20).add("- " + "لا تنشر في السياسة أبداً " * 20, 1.0, must_keep=True)
text, rep = CB.build([owner, big], header="ذاكرتك:", total_budget=200)
check("تعليمة المالك تبقى حتى فوق ميزانيتها (تُختصر لا تُحذف)", "لا تنشر في السياسة" in text and rep["sections"]["owner"]["kept"] == 1)
check("ما لا يتسع يُذكر عدده بدل قطعه بصمت", rep["sections"]["rel"]["dropped"] > 0 and "لم تُعرض لضيق" in text, rep)
check("الأعلى صلة أولاً", text.find("رقم 29") != -1 and (text.find("رقم 0 ") == -1 or text.find("رقم 29") < text.find("رقم 0 ")))
check("الإجمالي ضمن الميزانية الكلية", rep["tokens"] <= 200 + CB.estimate_tokens(owner.lines[0].text), rep["tokens"])
a = CB.Section("a", "أ:", 100).add("- المالك يفضّل منشورات قصيرة عن النفط", 1)
b = CB.Section("b", "ب:", 100).add("- المالك يفضّل منشورات قصيرة عن النفط", 1).add("- معلومة مختلفة عن القهوة", 0.5)
text, rep = CB.build([a, b])
check("إزالة التكرار بين الأقسام (يبقى الأعلى أولوية)", text.count("منشورات قصيرة") == 1 and rep["sections"]["b"]["duplicates"] == 1)
nums = CB.Section("n", "", 200).add("- موعد النشر الساعة 9 صباحاً", 1).add("- موعد النشر الساعة 11 صباحاً", 0.9)
check("سطران يختلفان في رقم فقط حقيقتان مختلفتان (لا تُدمجان)", CB.build([nums])[0].count("موعد النشر") == 2)
C = AM.coordinator_scope(11)
for i in range(40):
    AM.add(C, f"المالك يريد تغطية الملف رقم {i} بأسلوب {i}", "instruction", 4, meta={"source": "chat"})
AM.add(C, "المالك لا يريد الإيموجي إطلاقاً", "preference", 5, meta={"source": "owner_ui"})
brief = AM.coordinator_brief(11, "ماذا أنشر اليوم؟", [])
check("بريف المنسّق مسقوف مهما كثرت الذكريات", CB.estimate_tokens(brief) <= CB.default_budget("total", 1500) + 50
      and "الإيموجي" in brief, CB.estimate_tokens(brief))

print("4) الواجهة الموحدة والاسترجاع الواعي بالرسم")
api = MemoryAPI(manager=MemoryManager(), graph=graph)
E = AM.employee_scope("e11")
api.remember(E, "نور تكتب عن النفط وأسعاره", kind="instruction", importance=4, source="owner_ui")
api.remember_layer("e11", MemoryLayerType.SEMANTIC, "Research: جمهور النفط يتفاعل صباحاً", source="web", importance=2)
graph.facts = {"e11": ["جمهور نور يتفاعل مع تحليلات النفط أكثر من الأخبار"],
               "e11b": ["سامي ينشر عن الرياضة"]}
res = api.recall([E], "النفط والجمهور", 6, include_layers=True, include_graph=True)
origins = {r["origin"] for r in res}
check("نتائج من الذاكرة والطبقات والرسم مدموجة", {"memory", "layer", "graph"} <= origins, res)
check("كل نتيجة تحمل نطاقها ومصدرها", all(r["scope"] == E and r.get("origin") for r in res))
check("الرسم يُسأل عن الموظف المطلوب فقط", all(c[0] == "e11" for c in graph.calls if c[1] == "search"), graph.calls)
check("نص الويب في الطبقة يبقى external", any(r["origin"] == "layer" and r["trust_level"] == "external" for r in res))
try:
    api.recall([AM.employee_scope("e12")], "النفط", 3, include_graph=True)
    check("لا استرجاع لنطاق موظف مالك آخر", False)
except PermissionError:
    check("لا استرجاع لنطاق موظف مالك آخر", True)
iid = api.ingest_episode("e11", "حلقة عبر الواجهة")
check("الإدخال عبر الواجهة يعيد معرّفاً قابلاً للتتبّع", api.ingest_status(iid)["status"] == "PENDING")
m = api.remember(E, "معلومة مؤقتة للحذف", kind="fact", source="owner_ui")
check("الحذف عبر الواجهة", api.forget(m["id"], [E]) and not any(x["id"] == m["id"] for x in AM.list_memories([E])))
st = api.status()
check("حالة موحّدة: الفهرس وطابور الرسم", "index" in st and st["graph_ingest"].get("PENDING", 0) >= 1, st.get("graph_ingest"))

gateway.current.reset(token)
engine.dispose()
print()
if FAILED:
    print(f"❌ {len(FAILED)} فحص فشل: {FAILED}")
    sys.exit(1)
print("✅ كل فحوص سياق الذاكرة والرسم نجحت")
