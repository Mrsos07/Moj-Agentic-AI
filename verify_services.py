"""
تحقّق فصل الخدمات والتوسع (P0-7): الأدوار، فحص الإعداد، الصحة والجاهزية، سجل الخدمات والتصريف، الحالة
المشتركة بين العمليات، القائد الواحد للأعمال الدورية، البث الحي عبر PostgreSQL NOTIFY، والحواجز.

    MOJ_TEST_DATABASE_URL=postgresql+psycopg2://…/postgres .\\venv\\Scripts\\python.exe verify_services.py
"""
from __future__ import annotations

import os
import sys
import threading
import time
from datetime import datetime, timedelta

os.environ.setdefault("PYTHONUTF8", "1")
sys.stdout.reconfigure(encoding="utf-8")

from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.db.testing import bind_app, temp_database  # noqa: E402
from app.db import models as DBM  # noqa: E402

FAILED = []


def check(name, cond, detail=""):
    print(("  ✅ " if cond else "  ❌ ") + name + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILED.append(name)


engine = temp_database()
Session = sessionmaker(bind=engine)
bind_app(engine)
from scripts.security_fixture import setup  # noqa: E402

setup(31, [("s1", "alpha")], create_db=False)

from app.core import bulkheads as BH, service_runtime as SR  # noqa: E402
from app.services import shared_state as SS, task_checkpoints as TC  # noqa: E402

print("1) الأدوار وفحص الإعداد")
check("الافتراضي all = كل الأدوار في عملية واحدة", SR.parse_roles(None) == list(SR.ALL_ROLES))
check("أدوار جزئية", SR.parse_roles("api, workers") == ["api", "workers"])
try:
    SR.parse_roles("api,cron")
    check("دور مجهول يُرفض", False)
except ValueError:
    check("دور مجهول يُرفض", True)
base = {"DATABASE_URL": "postgresql+psycopg2://u:p@db/moj", "JWT_SECRET_KEY": "x", "ENCRYPTION_KEY": "y"}
check("عملية واحدة بإعداد سليم ⇒ لا مشاكل", SR.validate(base) == [], SR.validate(base))
p = SR.validate({**base, "MOJ_ROLES": "workers"})
check("أدوار موزّعة بلا AEOS_RUNTIME=durable ⇒ خطأ صريح", any("AEOS_RUNTIME=durable" in x for x in p), p)
check("عامل بلا XSUITE_URL حين المتصفح في حاوية أخرى ⇒ خطأ", any("XSUITE_URL" in x for x in p), p)
ok_split = {**base, "MOJ_ROLES": "workers", "AEOS_RUNTIME": "durable", "XSUITE_URL": "http://browser:5789",
            "LOGINX_URL": "http://browser:5000"}
check("عامل بإعداد موزّع كامل ⇒ سليم", SR.validate(ok_split) == [], SR.validate(ok_split))
check("browser بلا BACKEND_INTERNAL_URL ⇒ خطأ (callbacks)",
      any("BACKEND_INTERNAL_URL" in x for x in SR.validate({**base, "MOJ_ROLES": "browser", "AEOS_RUNTIME": "durable"})))
check("قاعدة غير PostgreSQL أو مفاتيح ناقصة أو حاجز خاطئ ⇒ أخطاء",
      len(SR.validate({"DATABASE_URL": "sqlite:///x", "BULKHEAD_LLM": "0"})) >= 4)
os.environ["XSUITE_URL"] = "http://browser:5789/"
check("اكتشاف الخدمات: <NAME>_URL أو هذا الجهاز", SR.service_url("xsuite", 5789) == "http://browser:5789"
      and SR.service_url("identity", 5990) == "http://127.0.0.1:5990")
os.environ.pop("XSUITE_URL")

print("2) الحالة المشتركة بين العمليات (PostgreSQL)")
SS.put("t", "k1", {"a": 1}, ttl=60, user_id=31)
check("put/get", SS.get("t", "k1") == {"a": 1})
SS.put("t", "short", 1, ttl=0.5)
time.sleep(0.7)
check("المهلة تُخفي القيمة المنتهية", SS.get("t", "short") is None)
SS.put("t", "once", "token", ttl=60)
got = []
bar = threading.Barrier(6)


def taker():
    bar.wait()
    got.append(SS.pop("t", "once"))


ts = [threading.Thread(target=taker) for _ in range(6)]
[t.start() for t in ts]
[t.join() for t in ts]
check("pop ذرّي: ستة متنافسين ⇒ واحد فقط يأخذ", got.count("token") == 1 and got.count(None) == 5, got)
check("add_once: الأولى تنجح والثانية ترفض", SS.add_once("n", "x", 60) and not SS.add_once("n", "x", 60))
from app.auth import internal as INT  # noqa: E402
from urllib.parse import parse_qs, urlsplit  # noqa: E402

q = {k: v[0] for k, v in parse_qs(urlsplit(INT.signed_url("http://b/cb", "login", 31)).query).items()}
INT._used.clear()
check("nonce الـcallback يُستهلك مرة عبر كل النسخ", INT.verify("login", 31, q["sig"], q["exp"], q["nonce"])
      and not INT.verify("login", 31, q["sig"], q["exp"], q["nonce"]))
from types import SimpleNamespace  # noqa: E402
from app.aeos.services import x_control as XC  # noqa: E402

cid = XC.create_pending(31, "turn-1", SimpleNamespace(id="s1"), "delete_post", [{"tweet_id": "1", "url": "u"}], {})
check("تأكيد X معلّق يُرى من أي نسخة", [p["confirmation_id"] for p in XC.pending_for(31)] == [cid])
results = []


def confirm():
    try:
        XC.take_pending(31, "turn-2", cid, SimpleNamespace(id="s1"), "delete_post")
        results.append("ok")
    except LookupError:
        results.append("gone")


ts = [threading.Thread(target=confirm) for _ in range(3)]
[t.start() for t in ts]
[t.join() for t in ts]
check("تأكيد واحد يُنفَّذ مرة واحدة رغم ثلاث نسخ متزامنة", results.count("ok") == 1, results)
cid2 = XC.create_pending(31, "turn-3", SimpleNamespace(id="s1"), "delete_post", [], {})
try:
    XC.take_pending(31, "turn-3", cid2, SimpleNamespace(id="s1"), "delete_post")
except PermissionError:
    pass
check("تأكيد مرفوض (نفس الرسالة) يبقى معلّقاً", any(p["confirmation_id"] == cid2 for p in XC.pending_for(31)))
from app.aeos.services import orchestrator as O  # noqa: E402

O.note_pending_plan(31, "حملة", ["alpha"])
check("خطة الحملة المنتظرة مشتركة", O.pending_plan(31)["topic"] == "حملة")
O.clear_pending_plan(31)
check("ومسحها مشترك", O.pending_plan(31) is None)
from app.aeos.employee import stock_media as SM  # noqa: E402

SM._share("31|topic", {"at": time.time(), "topic": "t", "items": [{"id": 1}], "taken": {}, "news_done": False})
SM._POOLS.clear()
check("مكتبة الوسائط تُبنى في عملية وتُقرأ في أخرى", (SM.get_pool("31|topic") or {}).get("items") == [{"id": 1}])
check("أخذ ملف من المكتبة مرة واحدة عبر العمليات", SM._claim("31|topic", "image:1") and not SM._claim("31|topic", "image:1"))
check("إعلان المكتبة للمالك مرة واحدة", SM.claim_announcement("31|topic") and not SM.claim_announcement("31|topic"))

print("3) سجل الخدمات، الجاهزية، والتصريف")
SR.start_registry()
me = next((i for i in SR.instances() if i["id"] == SR.INSTANCE), None)
check("العملية مسجّلة بأدوارها ونبضها", me and me["alive"] and me["roles"] == SR.roles(), me)
check("readiness: القاعدة على head ⇒ جاهزة", SR.readiness()["ok"], SR.readiness())
drained, resumed = [], []
SR.on_drain(lambda: drained.append(1))
SR.on_resume(lambda: resumed.append(1))
SR.request_state(SR.INSTANCE, "DRAINING")
check("التصريف: الخطافات تعمل والجاهزية false", drained and SR.draining() and not SR.readiness()["ok"])
SR._beat()
check("الحالة DRAINING في السجل", next(i for i in SR.instances() if i["id"] == SR.INSTANCE)["state"] == "DRAINING")
SR.request_state(SR.INSTANCE, "RUNNING")
check("الاستئناف يعيد الجاهزية", resumed and not SR.draining() and SR.readiness()["ok"])
with Session() as db:
    db.add(DBM.ServiceInstance(id="other-live", roles="workers", state="RUNNING", heartbeat_at=datetime.utcnow()))
    db.add(DBM.ServiceInstance(id="other-dead", roles="api", state="RUNNING",
                               heartbeat_at=datetime.utcnow() - timedelta(minutes=10)))
    db.commit()
check("الحي يظهر والميت لا", {"other-live"} <= SR.live_instance_ids() and "other-dead" not in SR.live_instance_ids())
for tid, owner in (("task-live-xx", "other-live"), ("task-dead-xx", "other-dead"), ("task-legacy-x", None)):
    TC.begin(tid, "chat", 31, title=tid)
    with Session() as db:
        db.query(DBM.TaskCheckpoint).filter_by(id=tid).update({"owner_instance": owner})
        db.commit()
marked = {t["id"] for t in TC.mark_interrupted_on_boot(live_instances=SR.live_instance_ids())}
check("إقلاع نسخة لا يعلّم مهام نسخة أخرى حية «مقطوعة»", "task-live-xx" not in marked
      and TC.get("task-live-xx")["status"] == "running")
check("مهام العمليات الميتة والقديمة تُعلَّم مقطوعة", {"task-dead-xx", "task-legacy-x"} <= marked)

print("4) قائد واحد للأعمال الدورية")
from app.aeos.runtime.durable_queue import DbLock  # noqa: E402
from app.services import periodic as PER  # noqa: E402


class FakeTrend:
    def __init__(self):
        self.started = self.stopped = 0

    def start(self):
        self.started += 1

    def stop(self):
        self.stopped += 1


ticks = []
PER.Periodic._non_x = staticmethod(lambda: ticks.append(1))
ta, tb = FakeTrend(), FakeTrend()
pa = PER.Periodic(ta, None, None, lock=DbLock("per_test"), owner="A")
pb = PER.Periodic(tb, None, None, lock=DbLock("per_test"), owner="B")
la, lb = pa.tick(), pb.tick()
pa.tick(), pb.tick()
check("مجدولان: واحد فقط قائد", la and not lb, (la, lb))
check("المجمّع الدوري للترند يعمل عند القائد وحده", ta.started == 1 and tb.started == 0)
check("tick غير X يعمل مرة واحدة لا مرتين", len(ticks) == 1, ticks)
from sqlalchemy import text  # noqa: E402

with engine.begin() as c:   # القائد مات: لم يجدّد قفله
    c.execute(text("UPDATE aeos_locks SET expires_at = :t WHERE name = 'per_test'"),
              {"t": datetime.utcnow() - timedelta(seconds=1)})
pb.tick()
pa.tick()
check("موت القائد ⇒ الاحتياط يتسلّم والقديم يتنحّى", pb.leader and tb.started == 1 and not pa.leader
      and ta.stopped == 1, (pb.leader, tb.started, pa.leader, ta.stopped))

print("5) البث الحي بين العمليات (PostgreSQL NOTIFY)")
from app.services import realtime_notify as RN  # noqa: E402

delivered = []
lst = RN.Listener(lambda uid, p: delivered.append((uid, p))).start()
check("المستمع متصل", lst.wait_connected(10))
RN.publish(31, {"type": "assistant_message", "message": "مرحبا من عامل"})
RN.publish(31, {"type": "task_update", "task": {"id": "t1"}})
RN.publish(31, {"type": "task_update", "task": {"id": "big", "blob": "س" * 6000}})
deadline = time.time() + 5
while len(delivered) < 3 and time.time() < deadline:
    time.sleep(0.1)
kinds = {(p["type"], (p.get("task") or {}).get("id")): p for _, p in delivered}
check("رسالة قابلة للإعادة تصل برقمها من الصندوق الصادر",
      kinds.get(("assistant_message", None), {}).get("seq") and kinds[("assistant_message", None)]["message"] == "مرحبا من عامل")
check("تحديث عابر صغير يصل مباشرة في NOTIFY", ("task_update", "t1") in kinds and "seq" not in kinds[("task_update", "t1")])
check("حمولة أكبر من حد NOTIFY تُنقل بمرجعها", ("task_update", "big") in kinds and kinds[("task_update", "big")].get("seq"))
check("كل الرسائل لصاحبها", all(uid == 31 for uid, _ in delivered))
lst.stop()

print("6) الحواجز (LLM / المتصفح / MCP)")
BH.configure("browser", 1, 0.6)
hold = BH.get("browser")
hold.acquire()
t0 = time.time()
try:
    BH.get("browser").acquire()
    check("المتصفح ممتلئ ⇒ Saturated بعد المهلة لا انتظار بلا حد", False)
except BH.Saturated:
    check("المتصفح ممتلئ ⇒ Saturated بعد المهلة لا انتظار بلا حد", 0.5 < time.time() - t0 < 3)
with BH.get("llm")():
    check("حاجز LLM مستقل: يعمل والمتصفح ممتلئ", BH.get("llm").in_use == 1)
with BH.get("mcp")():
    check("حاجز MCP مستقل", BH.get("mcp").in_use == 1)
hold.release()
check("أدوات X/Playwright تحت حاجز المتصفح، والبقية تحت MCP",
      BH.for_mcp_server("playwright_x") == "browser" and BH.for_mcp_server("x") == "browser"
      and BH.for_mcp_server("news") == "mcp")
from app.aeos.runtime import budget as B  # noqa: E402

B.configure_llm_bulkhead(3)
check("WorkerConfig يضبط حاجز LLM نفسه", BH.get("llm").size == 3)

print("7) عملية بلا دور api تكشف فحوص الصحة فقط")
from fastapi.testclient import TestClient  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
os.environ["MOJ_ROLES"] = "workers"
check("worker: /api مغلقة (404)", client.get("/api/aeos/health").status_code == 404)
check("worker: liveness متاحة", client.get("/health/live").status_code == 200
      and client.get("/health/live").json()["roles"] == ["workers"])
os.environ["MOJ_ROLES"] = "all"
r = client.get("/health/ready")
check("readiness عبر HTTP: 200 حين جاهز", r.status_code == 200 and r.json()["ok"], r.text[:200])
SR.drain("test")
check("readiness عبر HTTP: 503 أثناء التصريف", client.get("/health/ready").status_code == 503)
SR.resume()

SR.stop_registry()
engine.dispose()
print()
if FAILED:
    print(f"❌ {len(FAILED)} فحص فشل: {FAILED}")
    sys.exit(1)
print("✅ كل فحوص فصل الخدمات نجحت")
