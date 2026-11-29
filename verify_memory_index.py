"""
تحقّق فهرس الذاكرة (P0-5 المرحلة 2): خط التضمين، الطابور الصادر، Qdrant، البحث الهجين، الرجوع إلى
PostgreSQL، DLQ، المصالحة، وإعادة الفهرسة عند تغيير النموذج. تضمينات مزيّفة بلا شبكة.

    MOJ_TEST_DATABASE_URL=postgresql+psycopg2://…/postgres MOJ_TEST_QDRANT_URL=http://127.0.0.1:6333 \
    MOJ_TEST_QDRANT_API_KEY=… .\\venv\\Scripts\\python.exe verify_memory_index.py

بلا MOJ_TEST_QDRANT_URL تُتخطّى فحوص Qdrant الحيّة وتبقى فحوص الرجوع إلى PostgreSQL.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta

os.environ.setdefault("PYTHONUTF8", "1")
os.environ["MEMORY_INDEX_MAX_ATTEMPTS"] = "2"
sys.stdout.reconfigure(encoding="utf-8")

from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.db.testing import bind_app, temp_database  # noqa: E402  (isolates Qdrant first)
from app.db import models as DBM  # noqa: E402
from app.aeos.employee import topic_intel  # noqa: E402
from app.aeos.memory import agent_memory as AM  # noqa: E402
from app.aeos.memory import embeddings as EMB, indexer as IX, retrieval as RET, vector_store as VS  # noqa: E402
from app.aeos.memory.base import MemoryLayerType  # noqa: E402

FAILED = []
LIVE = bool(os.environ.get("QDRANT_URL"))


def check(name, cond, detail=""):
    print(("  ✅ " if cond else "  ❌ ") + name + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILED.append(name)


AXES = {"سياس": 0, "جمعة": 1, "نفط": 2, "رياض": 3, "طقس": 4, "قهوة": 5}
CALLS = []


def make_embed(model, dim=16, fail_first=0):
    state = {"fail": fail_first}

    def embed(texts):
        CALLS.append(len(texts))
        if state["fail"]:
            state["fail"] -= 1
            raise ConnectionError("transient provider error")
        out = []
        for t in texts:
            v = [0.01] * dim
            for cue, ax in AXES.items():
                if cue in t:
                    v[ax] += 3.0
            v[6 + sum(map(ord, t)) % (dim - 6)] += 0.3
            out.append(v)
        return out

    embed.model = model
    return embed


current = {"embed": make_embed("fake-v1")}
topic_intel.embedder_factory = lambda: current["embed"]

engine = temp_database()
Session = sessionmaker(bind=engine)
bind_app(engine)
AM._session = Session
from scripts.security_fixture import reviewed_fixture_actions, setup  # noqa: E402
from app.aeos.security import gateway  # noqa: E402

with Session() as _db:
    _db.add(DBM.User(id=8, email="owner8@example.com", password_hash="fixture"))
    _db.flush()
    _db.add(DBM.AIEmployee(id="e8a", user_id=8, account_username="gamma"))
    _db.commit()
fixture_token = setup(7, [("e7a", "alpha"), ("e7b", "beta")], create_db=False)
reviewed_fixture_actions(7, {"memory.delete"}).start()
C7, EA, EB = AM.coordinator_scope(7), AM.employee_scope("e7a"), AM.employee_scope("e7b")


def outbox(key):
    with Session() as db:
        return db.query(DBM.MemoryOutbox).filter_by(item_key=key).one_or_none()


def drain():
    return IX.MemoryIndexer().drain()


print("1) خط التضمين الموحّد")
EMB.reset()
pipe = EMB.pipeline()
pipe.batch = 2
CALLS.clear()
e = pipe.embed(["أ نص", "ب نص", "ج نص", "د نص", "هـ نص"])
check("دفعات مسقوفة (5 نصوص بدفعة 2 ⇒ 3 نداءات) ومعها اسم النموذج والأبعاد",
      CALLS == [2, 2, 1] and e.model == "fake-v1" and e.dim == 16, (CALLS, e.model if e else None))
CALLS.clear()
pipe.embed(["أ نص", "ب نص"])
check("الذاكرة المؤقتة: لا نداء لنص مُضمَّن", CALLS == [] and pipe.counters["cache_hits"] >= 2)
current["embed"] = make_embed("fake-v1", fail_first=1)
check("خطأ عابر يُعاد ثم ينجح", pipe.embed(["نص جديد للمحاولة"]) is not None and pipe.counters["retries"] >= 1)
current["embed"] = make_embed("fake-v1", dim=8)
try:
    pipe.embed(["نص بأبعاد مختلفة"])
    check("أبعاد مختلفة لنفس النموذج تُرفض", False)
except EMB.EmbeddingError:
    check("أبعاد مختلفة لنفس النموذج تُرفض", True)
current["embed"] = make_embed("fake-v1")
EMB.reset()

print("2) الطابور الصادر داخل المعاملة نفسها")
m1 = AM.add(C7, "المالك لا يريد السياسة يوم الجمعة", "preference", 5, meta={"source": "owner_ui"})
ob = outbox(f"agent:{m1['id']}")
check("كتابة الذكرى تُنشئ قيد PENDING معها", ob is not None and ob.status == "PENDING" and ob.op == "upsert")
with Session() as db:
    IX.enqueue(db, "agent", 999999)
    db.rollback()
check("التراجع عن المعاملة يلغي القيد", outbox("agent:999999") is None)
AM.reinforce(m1["id"], C7)
check("تغييران قبل الفهرسة ⇒ قيد واحد بـseq متزايد", outbox(f"agent:{m1['id']}").seq == 2)
with Session() as db:
    row = db.get(DBM.AgentMemory, m1["id"])
check("التضمين محفوظ مع اسم نموذجه", row.embedding and row.embedding_model == "fake-v1")

print("3) أكثر من 400 ذكرى: البحث يشمل الكل")
with Session() as db:
    old = datetime.utcnow() - timedelta(days=400)
    target = DBM.AgentMemory(scope=EA, kind="fact", content="الموظف يحب القهوة العربية بالهيل",
                             importance=2, created_at=old, updated_at=old, source_type="owner_ui", trust_level="owner")
    db.add(target)
    db.flush()
    IX.enqueue(db, "agent", target.id)
    for i in range(450):
        r = DBM.AgentMemory(scope=EA, kind="fact", content=f"ملاحظة روتينية رقم {i} عن جدول العمل",
                            importance=1, created_at=datetime.utcnow() - timedelta(minutes=i))
        db.add(r)
        db.flush()
        IX.enqueue(db, "agent", r.id)
    db.commit()
    target_id = target.id
hit = AM.search([EA], "وش يحب من القهوة؟", 3)
check("أقدم ذكرى خلف 450 أحدث منها تُسترجع (الطريقة القديمة تفحص آخر 400 فقط)",
      hit and hit[0]["id"] == target_id, hit[:1])

if LIVE:
    print("4) Qdrant: فهرسة متساوية القوى وعزل النطاقات")
    AM.add(EB, "بيتا تكتب عن الرياضة والنفط", "instruction", 4, meta={"source": "owner_ui"})
    gateway.current.reset(fixture_token)
    with gateway.execution(8):
        AM.add(AM.employee_scope("e8a"), "غاما تكتب عن النفط أيضاً", "instruction", 4, meta={"source": "owner_ui"})
    gateway.bind(7)
    n = drain()
    st = VS.store()
    name = st.collection("fake-v1", 16)
    count1 = st.count(name)
    check("الطابور فُرّغ إلى Qdrant", n > 450 and IX.outbox_counts().get("PENDING", 0) == 0, (n, IX.outbox_counts()))
    with Session() as db:
        IX.enqueue_many(db, "agent", [target_id], "upsert")
        db.commit()
    drain()
    check("إعادة الفهرسة لا تكرّر النقاط (معرّفات ثابتة)", st.count(name) == count1)
    before = dict(RET.stats)
    r_ea = AM.search([EA], "النفط والرياضة", 5, min_relevance=0)
    check("البحث يمرّ عبر Qdrant", RET.stats["vector"] > before["vector"])
    check("نطاق الموظف لا يرى ذاكرة زميله في Qdrant", all(m["scope"] == EA for m in r_ea))
    hits = st.search("fake-v1", 16, current["embed"](["النفط"])[0], scopes=[AM.employee_scope("e8a")], user_id=7,
                     table="agent", limit=10)
    check("مرشّح المستخدم في Qdrant يمنع نطاق مالك آخر حتى لو مُرِّر", hits == [], hits)
    check("كل نقطة تحمل النطاق والمستخدم", st._get().scroll(name, limit=1, with_payload=True)[0][0].payload["user_id"] == 7)

    print("5) الحالة والحذف والنسخ تصل إلى الفهرس")
    v2 = AM.add(C7, "المالك لا يريد السياسة يوم الجمعة نهائياً", "preference", 5, meta={"source": "owner_ui"})
    drain()
    ids = {rid for _, rid in st.scroll_ids(name)}
    check("النسخة الجديدة مفهرسة والسابقة أُزيلت", v2["id"] in ids and m1["id"] not in ids)
    AM.set_status(v2["id"], [C7], "QUARANTINED", "test")
    drain()
    check("العزل يُزيل النقطة", v2["id"] not in {rid for _, rid in st.scroll_ids(name)})
    AM.set_status(v2["id"], [C7], "ACTIVE")
    drain()
    check("الإعادة تُرجعها", v2["id"] in {rid for _, rid in st.scroll_ids(name)})
    AM.delete(v2["id"], [C7])
    drain()
    check("الحذف يُزيل النقطة", v2["id"] not in {rid for _, rid in st.scroll_ids(name)})

    print("6) تعطّل Qdrant ⇒ رجوع إلى PostgreSQL بلا حرق المحاولات")
    good = VS.store()
    VS.reset(VS.QdrantMemoryStore(url="http://127.0.0.1:1", api_key="x", timeout=1))
    before = dict(RET.stats)
    hit = AM.search([EA], "وش يحب من القهوة؟", 3)
    check("الاسترجاع يعمل من متجهات PostgreSQL", hit and hit[0]["id"] == target_id
          and RET.stats["pg_vector"] > before["pg_vector"], hit[:1])
    m3 = AM.add(EA, "الموظف يتابع الطقس كل صباح", "fact", 3, meta={"source": "owner_ui"})
    w = IX.MemoryIndexer()
    w.run_once()
    w.run_once()
    ob = outbox(f"agent:{m3['id']}")
    check("القيد يبقى PENDING بلا محاولات أثناء التعطّل", ob.status == "PENDING" and ob.attempts == 0, (ob.status, ob.attempts))
    VS.reset(good)
    drain()
    check("عند العودة يُفهرس ما تراكم", outbox(f"agent:{m3['id']}").status == "COMPLETED")

    print("7) DLQ وسياج seq")
    m4 = AM.add(EA, "الموظف ينشر عن الطقس مساءً", "fact", 3, meta={"source": "owner_ui"})
    real_upsert = good.upsert
    good.upsert = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("index write failed"))
    for _ in range(2):
        with Session() as db:
            db.query(DBM.MemoryOutbox).filter_by(item_key=f"agent:{m4['id']}").update({"available_at": datetime.utcnow()})
            db.commit()
        IX.MemoryIndexer().run_once()
    ob = outbox(f"agent:{m4['id']}")
    check("فشل متكرر ⇒ DEAD مع آخر خطأ", ob.status == "DEAD" and "index write failed" in (ob.last_error or ""), (ob.status, ob.last_error))
    good.upsert = real_upsert
    check("إعادة DLQ ثم الفهرسة تنجح", IX.retry_dead() == 1 and drain() >= 1
          and outbox(f"agent:{m4['id']}").status == "COMPLETED")
    AM.reinforce(m4["id"], EA)
    w = IX.MemoryIndexer()
    with Session() as db:
        claimed = w._claim(db)
    AM.reinforce(m4["id"], EA)
    with Session() as db:
        for c in claimed:
            w._finish(db, c)
        db.commit()
    check("تغيير أثناء الفهرسة لا يُعلَّم منجزاً (seq)", outbox(f"agent:{m4['id']}").status == "PENDING")
    drain()

    print("8) المصالحة")
    good.delete([("agent", target_id)])
    good.upsert("fake-v1", 16, [("agent", 987654, [0.1] * 16, {"scope": EA, "user_id": 7})])
    res = IX.reconcile(fix=True)
    check("المصالحة تكتشف المفقود والزائد", res["missing"] == 1 and res["stale"] == 1, res)
    drain()
    res = IX.reconcile(fix=False)
    check("بعد الإصلاح: متطابقان والمجموعة READY", res["missing"] == 0 and res["stale"] == 0 and res["ready"], res)

    print("9) تغيير نموذج التضمين ⇒ مجموعة جديدة وإعادة فهرسة آمنة")
    current["embed"] = make_embed("fake-v2", dim=20)
    EMB.reset()
    bf = IX.backfill(batch=200)
    drain()
    new = good.collection("fake-v2", 20)
    expected = IX.reconcile(fix=False)
    check("Backfill بمؤشر استئناف يملأ المجموعة الجديدة", bf["collection"] == new and expected["ready"]
          and good.count(new) == expected["expected"], (bf, expected))
    with Session() as db:
        row = db.get(DBM.AgentMemory, target_id)
    check("الصفوف أُعيد تضمينها بالنموذج الجديد", row.embedding_model == "fake-v2" and len(json.loads(row.embedding)) == 20)
    check("المجموعة القديمة باقية حتى الحذف الصريح", name in good.list_collections())
    bf2 = IX.backfill(batch=200)
    check("Backfill ثانٍ يستأنف من المؤشر بلا تكرار", bf2["enqueued_now"] == 0, bf2)
    hit = AM.search([EA], "وش يحب من القهوة؟", 3)
    check("البحث على النموذج الجديد", hit and hit[0]["id"] == target_id)

    print("10) طبقات الدورة وحذف الموظف")
    from app.aeos.memory.manager import MemoryManager

    mm = MemoryManager()
    mm.remember("e7b", MemoryLayerType.SEMANTIC, "Research on coffee: قهوة مختصة في الرياض", importance=2, source="web")
    drain()
    recs = mm.recall("e7b", MemoryLayerType.SEMANTIC, query="قهوة", limit=5)
    check("الاسترجاع الدلالي للطبقة يمرّ بالبحث الهجين", recs and "coffee" in recs[0].content and recs[0].trust_level == "external")
    from app.aeos.employee.repository import SqlEmployeeRepository

    SqlEmployeeRepository(session_factory=Session).delete("e7b")
    drain()
    left = good.search("fake-v2", 20, current["embed"](["قهوة"])[0], scopes=[EB], user_id=None, table="layer", limit=5)
    check("حذف الموظف يمحو نقاطه من الفهرس", left == [], left)

print("11) بلا مزوّد تضمين: نص كامل في PostgreSQL بسوابق عربية")
current["embed"] = None
topic_intel.embedder_factory = lambda: None
EMB.reset()
AM.add(C7, "المالك يتجنب السياسة في منشورات الأسبوع", "preference", 3, meta={"source": "owner_ui"})
hit = AM.search([C7], "سياسة", 3, min_relevance=0)
check("«سياسة» تجد «السياسة» عبر فهرس النص الكامل", any("السياسة" in m["content"] for m in hit), hit)
check("tsquery يُبنى من حروف الكلمات فقط", "&" not in RET.tsquery("x & y | ! السياسة:*") and "!" not in RET.tsquery("x !y"))

engine.dispose()
print()
if not LIVE:
    print("⚠️ MOJ_TEST_QDRANT_URL غير مضبوط: فحوص Qdrant الحيّة (4–10) تُخطّيت")
if FAILED:
    print(f"❌ {len(FAILED)} فحص فشل: {FAILED}")
    sys.exit(1)
print("✅ كل فحوص فهرس الذاكرة نجحت")
