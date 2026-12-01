"""
تحقّق سير العمل الدائم للحملات (P0-6): الحالة في PostgreSQL، مالك واحد لكل tick، أدلة سجل الأفعال قبل
التقارير، الانهيار قبل/أثناء/بعد الفعل الخارجي، تكرار الاستدعاءات، التنافس، انقطاع الشبكة، المهلة،
الإلغاء، الإعادة، التعويض، والاستئناف بعد إعادة التشغيل. موزّع مزيّف — بلا X وبلا شبكة.

    MOJ_TEST_DATABASE_URL=postgresql+psycopg2://…/postgres .\\venv\\Scripts\\python.exe verify_workflows.py
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

os.environ.setdefault("PYTHONUTF8", "1")
os.environ["WORKFLOW_HEARTBEAT_TIMEOUT_SECONDS"] = "60"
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
from scripts.security_fixture import reviewed_fixture_actions, setup  # noqa: E402

setup(21, [("w1", "alpha"), ("w2", "beta"), ("w3", "gamma")], create_db=False)
reviewed_fixture_actions(21, {"workflow.retry_unknown"}).start()

from app.aeos.services import workflows as WF  # noqa: E402
from app.aeos.runtime.durable_queue import DbLock  # noqa: E402
from app.aeos.runtime.journal import ActionJournal, step_key  # noqa: E402
from app.services import task_checkpoints as TC  # noqa: E402

PUSHED = []
WF._push = lambda uid, sid, text: PUSHED.append((uid, sid, text))


def steps_for(*handles):
    ids = {"alpha": "w1", "beta": "w2", "gamma": "w3"}
    return [{"employee_id": ids[h], "handle": h, "payload": {"directed_topic": "x"}, "caps": ["publish_content"],
             "label": f"نشر {h}"} for h in handles]


def step(sid):
    with Session() as db:
        s = db.get(DBM.WorkflowStep, sid)
        db.expunge(s)
        return s


def wf(wid):
    with Session() as db:
        w = db.get(DBM.Workflow, wid)
        db.expunge(w)
        return w


def journal_row(sid, status, url=""):
    with Session() as db:
        db.add(DBM.ActionJournalRecord(idempotency_key=step_key(sid, "publish_content", "", "publish"),
                                       job_id="job-x", employee_id="w1", capability="publish_content",
                                       status=status, workflow_step_id=sid,
                                       result_json=json.dumps({"tweet_url": url}) if url else None))
        db.commit()


def stale(sid, seconds=600):
    with Session() as db:
        db.query(DBM.WorkflowStep).filter_by(id=sid).update(
            {"heartbeat_at": datetime.utcnow() - timedelta(seconds=seconds)})
        db.commit()


def events(wid, type_=None):
    return [e for e in WF.detail(wid, 21)["events"] if type_ is None or e["type"] == type_]


print("1) الحالة في PostgreSQL مع أحداث وسجل مهام")
w1 = WF.create_campaign(21, "s-1", "حملة الأولى", steps_for("alpha", "beta"), correlation_id="corr-1")
d = WF.detail(w1, 21)
check("سير العمل وخطواته ومعرّف الربط محفوظة", d["status"] == "RUNNING" and d["correlation_id"] == "corr-1"
      and [s["status"] for s in d["steps"]] == ["PENDING", "PENDING"])
check("أحداث الإنشاء مسجّلة (إلحاق فقط)", [e["type"] for e in d["events"]] == ["created", "step_created", "step_created"])
task = TC.get(w1)
check("الحملة تظهر في سجل التنفيذ بالواجهة", task and task["kind"] == "campaign" and task["status"] == "running"
      and len(task.get("steps") or []) == 2, task)
try:
    WF.detail(w1, 99)
    check("لا يرى مستخدم آخر الحملة", False)
except LookupError:
    check("لا يرى مستخدم آخر الحملة", True)

print("2) مالك واحد لكل tick ولا توزيع مكرر")
calls = []
lock_a, lock_b = DbLock("aeos_workflows_test"), DbLock("aeos_workflows_test")
ra = WF.WorkflowRunner(dispatch=lambda s: calls.append(("A", s["id"])), owner="A", lock=lock_a)
rb = WF.WorkflowRunner(dispatch=lambda s: calls.append(("B", s["id"])), owner="B", lock=lock_b)
ta, tb = ra.tick(), rb.tick()
time.sleep(0.3)
check("القائد وحده يعمل في الـtick", ta["leader"] == 1 and tb["leader"] == 0, (ta, tb))
for _ in range(3):
    ra.tick(), rb.tick()
time.sleep(0.3)
check("كل خطوة وُزّعت مرة واحدة فقط", sorted(c[1] for c in calls) == sorted(s["id"] for s in d["steps"])
      and {c[0] for c in calls} == {"A"}, calls)
w_race = WF.create_campaign(21, "s-r", "تنافس", steps_for("alpha", "beta", "gamma"))
got, barrier = [], threading.Barrier(4)


def grab(owner):
    barrier.wait()
    got.extend(s["id"] for s in WF.claim_due(owner, 3))


threads = [threading.Thread(target=grab, args=(f"O{i}",)) for i in range(4)]
[t.start() for t in threads]
[t.join() for t in threads]
check("أربعة عمال يتنافسون: كل خطوة لعامل واحد (CAS + SKIP LOCKED)", len(got) == 3 and len(set(got)) == 3, got)

print("3) الانهيار قبل الفعل الخارجي ⇒ إعادة آمنة")
a_id, b_id = d["steps"][0]["id"], d["steps"][1]["id"]
stale(a_id)
r = WF.reclaim_stale()
check("خطوة بلا نبض وبلا أي فعل على X ⇒ PENDING لإعادة التوزيع", step(a_id).status == "PENDING"
      and any(x["id"] == a_id for x in r), r)
again = WF.claim_due("A", 4)
check("وُزّعت من جديد مع زيادة المحاولة ورمز السياج", any(s["id"] == a_id for s in again)
      and step(a_id).attempts == 2 and step(a_id).lease_token == 2)

print("4) الانهيار بعد الفعل الخارجي ⇒ النتيجة من سجل الأفعال بلا تكرار")
journal_row(b_id, "SUCCEEDED", "https://x.com/beta/status/555")
stale(b_id)
WF.reclaim_stale()
check("نُشر ثم مات العامل قبل الإبلاغ ⇒ SUCCEEDED بالرابط من X", step(b_id).status == "SUCCEEDED"
      and step(b_id).result_url == "https://x.com/beta/status/555")
check("ولا يُعاد توزيعها", all(s["id"] != b_id for s in WF.claim_due("A", 4)))

print("5) الانهيار أثناء الفعل ⇒ UNKNOWN (فشل مغلق)")
w2 = WF.create_campaign(21, "s-2", "حملة الانقطاع", steps_for("alpha", "gamma"))
s2 = {s["handle"]: s for s in WF.claim_due("A", 4) if s["workflow_id"] == w2}
journal_row(s2["alpha"]["id"], "INTENT")
stale(s2["alpha"]["id"])
WF.reclaim_stale()
check("INTENT بلا نتيجة ⇒ UNKNOWN، لا إعادة تلقائية", step(s2["alpha"]["id"]).status == "UNKNOWN"
      and all(s["id"] != s2["alpha"]["id"] for s in WF.claim_due("A", 4)))
check("حتى تقرير نجاح متأخر لا يغيّر الحسم", WF.record_step_result(s2["alpha"]["id"], True, "u") is None)

print("6) تكرار الاستدعاءات وسياج الرمز")
g = s2["gamma"]
check("استدعاء من موزّع قديم (رمز سابق) بالفشل يُتجاهل",
      WF.record_step_result(g["id"], False, detail="x", lease_token=g["token"] - 1) is None
      and step(g["id"]).status == "DISPATCHED")
before = len(PUSHED)
check("أول نتيجة تُعتمد", WF.record_step_result(g["id"], True, "https://x.com/gamma/status/7",
                                                kind="publish_content", lease_token=g["token"]) == "SUCCEEDED")
WF.record_step_result(g["id"], True, "https://x.com/gamma/status/8", lease_token=g["token"])
WF.record_step_result(g["id"], False, detail="مكرر", lease_token=g["token"])
check("التكرار لا يكتب فوقها ويُسجَّل حدثاً", step(g["id"]).result_url == "https://x.com/gamma/status/7"
      and len([e for e in events(w2, "duplicate_callback") if e["step_id"] == g["id"]]) == 2)
check("خلاصة واحدة للحملة رغم التكرار", len(PUSHED) == before + 1 and "❓ @alpha" in PUSHED[-1][2]
      and wf(w2).status == "PARTIAL", PUSHED[-1:])
WF.maybe_finalize(w2)
WF.finalize_due()
check("إعادة الإنهاء لا ترسل خلاصة ثانية", len(PUSHED) == before + 1)
with Session() as db:
    msgs = db.query(DBM.Message).filter(DBM.Message.intent == "aeos_campaign_result",
                                        DBM.Message.content.like("%حملة الانقطاع%")).count()
check("الخلاصة محفوظة في المحادثة مرة واحدة", msgs == 1, msgs)

print("7) انقطاع الشبكة ⇒ إعادة بمهلة ثم فشل نهائي")
w3 = WF.create_campaign(21, "s-3", "حملة الشبكة", steps_for("alpha"))
s3 = WF.claim_due("A", 4)
s3 = next(s for s in s3 if s["workflow_id"] == w3)
check("خطأ شبكة ⇒ PENDING بمهلة", WF.record_step_result(s3["id"], False, detail="Connection reset by peer",
                                                         lease_token=s3["token"]) == "PENDING"
      and step(s3["id"]).available_at > datetime.utcnow())
for _ in range(2):
    with Session() as db:
        db.query(DBM.WorkflowStep).filter_by(id=s3["id"]).update({"available_at": datetime.utcnow()})
        db.commit()
    c = next(s for s in WF.claim_due("A", 4) if s["id"] == s3["id"])
    WF.record_step_result(c["id"], False, detail="timeout while posting", lease_token=c["token"])
check("بعد استنفاد المحاولات ⇒ FAILED مع السبب", step(s3["id"]).status == "FAILED"
      and step(s3["id"]).attempts == 3 and "timeout" in step(s3["id"]).error)
w3b = WF.create_campaign(21, "s-3b", "حملة الرفض", steps_for("beta"))
s3b = next(s for s in WF.claim_due("A", 4) if s["workflow_id"] == w3b)
check("فشل قرار (رفض الحارس، ليس شبكة) لا يُعاد", WF.record_step_result(
    s3b["id"], False, detail="رفض حارس الشخصية: خارج التخصص", lease_token=s3b["token"]) == "FAILED")

print("8) مفتاح سجل الأفعال بنطاق الخطوة: لا نشر مكرر عبر المهام")
queue = SimpleNamespace(assert_fence=lambda db, lease: None, mark_effects=lambda db, lease: None)
j1 = ActionJournal(queue, SimpleNamespace(job_id="job-1", token=1, employee_id="w1"), "cyc-1", step_id="ws_idem")
state, eid = j1.begin("publish_content", "", resume_key="publish")
j1.finish(eid, "SUCCEEDED", output={"tweet_url": "https://x.com/alpha/status/9"})
j2 = ActionJournal(queue, SimpleNamespace(job_id="job-2", token=1, employee_id="w1"), "cyc-2", step_id="ws_idem")
check("المحاولة الثانية للخطوة (مهمة أخرى) ⇒ done", state == "proceed"
      and j2.begin("publish_thread", "", resume_key="publish")[0] == "done")
j3 = ActionJournal(queue, SimpleNamespace(job_id="job-3", token=1, employee_id="w1"), "cyc-3", step_id="ws_idem2")
j3.begin("like_post", "https://x.com/a/status/1", resume_key="like_post:https://x.com/a/status/1")
j4 = ActionJournal(queue, SimpleNamespace(job_id="job-4", token=1, employee_id="w1"), "cyc-4", step_id="ws_idem2")
check("فعل بدأ ولم يُحسم ⇒ unknown لا تكرار", j4.begin("like_post", "https://x.com/a/status/1",
                                                      resume_key="like_post:https://x.com/a/status/1")[0] == "unknown")
j5 = ActionJournal(queue, SimpleNamespace(job_id="job-5", token=1, employee_id="w1"), "cyc-5")
check("خارج الحملات المفتاح بنطاق المهمة كما كان", j5.begin("publish_content", "", resume_key="publish")[0] == "proceed")

print("9) المهلة: خلاصة جزئية موثوقة ونتائج متأخرة قابلة للتتبع")
w4 = WF.create_campaign(21, "s-4", "حملة المهلة", steps_for("alpha", "beta", "gamma"), timeout_s=1)
s4 = sorted([s for s in WF.claim_due("A", 2) if s["workflow_id"] == w4], key=lambda s: s["handle"])
WF.record_step_result(s4[0]["id"], True, "https://x.com/alpha/status/41", kind="publish_content",
                      lease_token=s4[0]["token"])
time.sleep(1.2)
n = len(PUSHED)
WF.finalize_due()
steps4 = {s["handle"]: s for s in WF.detail(w4, 21)["steps"]}
check("عند المهلة: خلاصة واحدة جزئية", len(PUSHED) == n + 1 and wf(w4).status == "PARTIAL"
      and "⏳ @" in PUSHED[-1][2])
check("خطوة لم تبدأ ⇒ TIMED_OUT ولا تُوزّع متأخرة", [s["status"] for s in steps4.values()].count("TIMED_OUT") == 1
      and not [s for s in WF.claim_due("A", 4) if s["workflow_id"] == w4])
late = next(s for s in s4 if s["handle"] != "alpha")
WF.record_step_result(late["id"], True, "https://x.com/late/status/42", lease_token=late["token"])
check("النتيجة المتأخرة تُحفظ ويُسجَّل حدثها بلا خلاصة ثانية", len(PUSHED) == n + 1
      and step(late["id"]).status == "SUCCEEDED" and events(w4, "late_result"))

print("10) الإلغاء والإعادة والتعويض")
w5 = WF.create_campaign(21, "s-5", "حملة للإلغاء", steps_for("alpha", "beta"))
WF.cancel(w5, 21)
check("الإلغاء: الخطوات المنتظرة CANCELLED وخلاصة", wf(w5).status == "CANCELLED"
      and all(s["status"] == "CANCELLED" for s in WF.detail(w5, 21)["steps"]))
try:
    WF.retry_step(w2, s2["alpha"]["id"], 21)
    check("إعادة خطوة UNKNOWN تتطلب تأكيد المالك أنها لم تُنشر", False)
except PermissionError:
    check("إعادة خطوة UNKNOWN تتطلب تأكيد المالك أنها لم تُنشر", True)
WF.retry_step(w2, s2["alpha"]["id"], 21, verified_not_posted=True)
with Session() as db:
    unresolved = db.query(DBM.ActionJournalRecord).filter_by(workflow_step_id=s2["alpha"]["id"], status="INTENT").count()
check("بعد التأكيد: الخطوة PENDING وسجلها المعلّق محسوم FAILED", step(s2["alpha"]["id"]).status == "PENDING"
      and unresolved == 0)
from app.aeos.services import x_control as XC  # noqa: E402
from app.aeos import bootstrap as BS  # noqa: E402

deletes = []
XC.run_background = lambda cfg, action, targets, fields: deletes.append((cfg.id, action, targets[0]["tweet_id"]))
BS.get_platform = lambda: SimpleNamespace(repository=SimpleNamespace(get=lambda eid: SimpleNamespace(id=eid)))
res = WF.compensate(w2, 21)
check("التعويض يطلب حذف المنشور الناجح برقمه", deletes == [("w3", "delete_post", "7")] and len(res["requested"]) == 1, deletes)
WF.compensate(w2, 21)
check("التعويض لا يتكرر للخطوة نفسها", len(deletes) == 1 and step(g["id"]).compensation == "REQUESTED")

print("11) الاستئناف بعد إعادة التشغيل")
w6 = WF.create_campaign(21, "s-6", "حملة الإقلاع", steps_for("alpha"))
dead = next(s for s in WF.claim_due("old-process", 4) if s["workflow_id"] == w6)
stale(dead["id"])
resumed = []
rc = WF.WorkflowRunner(dispatch=lambda s: resumed.append(s["id"]), owner="new-process", lock=DbLock("aeos_wf_boot"))
rc.tick()
time.sleep(0.3)
check("عملية جديدة تستعيد خطوة العملية الميتة وتوزّعها", resumed == [dead["id"]]
      and step(dead["id"]).lease_owner == "new-process", resumed)
check("الحملات لا تُعلَّم «مقطوعة بانتظار المالك» عند الإقلاع",
      all(t.get("id") != w6 for t in TC.mark_interrupted_on_boot()) and TC.get(w6)["status"] == "running")
alive = WF.WorkflowRunner(dispatch=lambda s: time.sleep(0.6), owner="hb", lock=DbLock("aeos_wf_hb"))
w7 = WF.create_campaign(21, "s-7", "حملة النبض", steps_for("beta"))
alive.tick()
sid7 = next(s.id for s in [step(x["id"]) for x in WF.detail(w7, 21)["steps"]])
stale(sid7, 30)
alive.tick()
check("الموزّع الحي يجدّد النبض فلا تُستعاد خطوته", step(sid7).heartbeat_at > datetime.utcnow() - timedelta(seconds=5)
      and step(sid7).status == "DISPATCHED")
time.sleep(0.8)

print("12) التتبّع من الواجهة")
det = WF.detail(w1, 21)
beta = next(s for s in det["steps"] if s["handle"] == "beta")
check("تفاصيل الحملة تعرض الأفعال الخارجية لكل خطوة", beta["external_actions"]
      and beta["external_actions"][0]["url"] == "https://x.com/beta/status/555")
lst = WF.list_for_user(21)
check("قائمة الحملات بعدد الناجح", any(x["id"] == w2 and x["steps_succeeded"] == 1 for x in lst))
from app.aeos.services import employee_mission as EM  # noqa: E402

notes = []
BS.get_platform = lambda: SimpleNamespace(notify_owner=lambda eid, text, intent="": notes.append(text))
EM.dispatch_directed(SimpleNamespace(id="w2", account_username="beta", user_id=21),
                     {"workflow_step_id": b_id, "workflow_lease_token": 1}, ["publish_content"], "نشر", resume_of="old")
check("استئناف أمر قديم لخطوة حُسمت لا يعيد الدورة", notes and "لن أكرّره" in notes[-1])

engine.dispose()
print()
if FAILED:
    print(f"❌ {len(FAILED)} فحص فشل: {FAILED}")
    sys.exit(1)
print("✅ كل فحوص سير العمل الدائم نجحت")
