"""
verify_x_session.py — جلسة X للموظف: إعادة رفع الكوكيز داخل الموظف، اختبار الصلاحية وأخطاء التفاعل،
والموافقات للتوجيه المباشر فقط بينما المحرك آلي.

قاعدة مؤقتة (MOJ_TEST_DATABASE_URL على الخادم نفسه بقاعدة postgres)، ومجلد كوكيز مؤقت، وفحص حيّ وهمي.

    .\\venv\\Scripts\\python.exe verify_x_session.py
"""
from __future__ import annotations

import json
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


def check(name, ok, detail=""):
    print(f"  {'✅' if ok else '❌'} {name}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED.append(name)


from scripts.security_fixture import setup  # noqa: E402

setup(1, [("emp-s1", "acc1")])
from app.aeos.security import gateway, ledger, policy  # noqa: E402
from app.aeos.services import x_session as XS  # noqa: E402

XS.COOKIES_DIR = Path(tempfile.mkdtemp(prefix="xs_cookies_"))
NOW = time.time()


def cookies(auth=True, ct0=True, days=30):
    out = []
    if auth:
        out.append({"name": "auth_token", "value": "a" * 40, "domain": ".x.com", "path": "/",
                    "expirationDate": NOW + days * 86400, "httpOnly": True, "secure": True})
    if ct0:
        out.append({"name": "ct0", "value": "c" * 32, "domain": ".x.com", "path": "/",
                    "expirationDate": NOW + 300 * 86400, "secure": True})
    return out


cfg = SimpleNamespace(id="emp-s1", user_id=1, account_username="acc1", cookie_label="acc1", platform="x")
LIVE = {"state": "ok", "logged_in": True, "handle": "acc1"}
live_calls = []


def live(c, lock_timeout):
    live_calls.append(c.id)
    return dict(LIVE)


# ═════════════════════════ 1) الموافقات: التوجيه المباشر فقط ═════════════════════════
print("1) المحرك آلي ضمن الحدود، والموافقة للتوجيه المباشر")
for tool in ("retweet", "follow", "bookmark", "post_tweet", "like", "reply", "quote"):
    v = policy.evaluate(f"mcp.x.{tool}", reserved_action=True)
    check(f"دورة المحرك (فعل محجوز في السجل) ⇒ {tool} تلقائي", v.decision == policy.Decision.ALLOW, v)
for tool in ("retweet", "follow", "bookmark"):
    check(f"نفس الفعل بلا حجز دورة (توجيه مباشر/منسّق) ⇒ {tool} بموافقة",
          policy.evaluate(f"mcp.x.{tool}").decision == policy.Decision.REQUIRE_APPROVAL)
check("التراجع والحذف يبقيان بموافقة حتى داخل الدورة", all(
    policy.evaluate(f"mcp.x.{t}", reserved_action=True).decision == policy.Decision.REQUIRE_APPROVAL
    for t in ("unfollow", "unretweet", "unlike", "delete_tweet")))
from app.aeos.decision.engine import ENGAGEMENT_BUDGETS  # noqa: E402

check("سجل الأفعال يحجز إعادة النشر/المتابعة/الحفظ بحدودها اليومية ولكل دورة",
      {"retweet_post", "follow_user", "bookmark_post"} <= set(policy.AUTONOMOUS_X_TOOLS.values())
      and {"retweet_post", "follow_user", "bookmark_post"} <= set(ENGAGEMENT_BUDGETS))
check("أداة خارجية للقراءة داخل دورة المحرك ⇒ تلقائية",
      policy.evaluate("external.tavily.tavily_search", engine_read=True).decision == policy.Decision.ALLOW)
check("نفس الأداة من المنسّق ⇒ بموافقة",
      policy.evaluate("external.tavily.tavily_search").decision == policy.Decision.REQUIRE_APPROVAL)

captured = []
_orig_decide, _orig_owner = gateway._decide, gateway.owner
gateway._decide = lambda action, agent, args, **kw: captured.append((action, kw.get("engine_read")))
gateway.owner = lambda agent="", **kw: None
tav = {"slug": "tavily", "scope": {"employees": True, "coordinator": True}, "enabled": True,
       "allowed_tools": ["tavily_search", "tavily_crawl"],
       "tools": [{"name": "tavily_search", "inputSchema": {"type": "object"}},
                 {"name": "tavily_crawl", "inputSchema": {"type": "object"}}],
       "tool_roles": {"tavily_search": "search", "tavily_crawl": "skip"}}
try:
    with gateway.execution(1, "emp-s1"):
        gateway.external(tav, "tavily_search", {})
        tok = gateway._engine_cycle.set(True)
        try:
            gateway.external(tav, "tavily_search", {})
            gateway.external(tav, "tavily_crawl", {})
        finally:
            gateway._engine_cycle.reset(tok)
finally:
    gateway._decide, gateway.owner = _orig_decide, _orig_owner
check("القراءة التلقائية فقط داخل دورة المحرك ولأدوار القراءة المعلنة",
      captured == [("external.tavily.tavily_search", False), ("external.tavily.tavily_search", True),
                   ("external.tavily.tavily_crawl", False)], captured)
check("علامة دورة المحرك لا تُضبط خارج gateway.runtime", not gateway.in_engine_cycle())

# ═════════════════════════ 2) فحص الصفحة والملف ═════════════════════════
print("2) تصنيف صفحة X وفحص ملف الكوكيز (بلا شبكة)")
from app.core.system_loader import mcp_module  # noqa: E402

PX = mcp_module("playwright_x", "server.py")
check("الدخول قائم (رابط الملف الشخصي)", PX.classify_session("https://x.com/home", "acc1")["state"] == "ok")
check("تحويل لصفحة الدخول ⇒ خرج", PX.classify_session("https://x.com/i/flow/login?redirect_after_login=%2Fhome", "")["state"] == "logged_out")
check("قفل الحساب ⇒ locked", PX.classify_session("https://x.com/account/access", "")["state"] == "locked")
check("تعليق ⇒ suspended", PX.classify_session("https://x.com/home", "acc1", "Your account is suspended")["state"] == "suspended")
check("check_session مسجّلة وعقد وسائطها في البوابة", "check_session" in PX.PlaywrightXMCP._TOOLS and
      "check_session" in __import__("app.aeos.security.builtin", fromlist=["FIELDS"]).FIELDS["playwright_x"])
ok_state = XS.validate_upload(cookies())
check("ملف إضافة المتصفح (قائمة) ⇒ حالة Playwright صالحة", ok_state["cookies"] and not XS.inspect_state(ok_state)["problems"])
for bad, why in ((cookies(auth=False), "auth_token"), (cookies(ct0=False), "ct0"), (cookies(days=-2), "منتهي")):
    try:
        XS.validate_upload(bad)
        check(f"ملف بلا/منتهي {why} ⇒ رفض قبل الحفظ", False)
    except ValueError as exc:
        check(f"ملف بلا/منتهي {why} ⇒ رفض قبل الحفظ برسالة واضحة", why in str(exc), str(exc))
check("فحص الملف لا يعيد قيمة سرّية", "a" * 40 not in json.dumps(XS.inspect_state(ok_state)))

# ═════════════════════════ 3) إعادة الرفع داخل الموظف ═════════════════════════
print("3) إعادة رفع الكوكيز لحساب الموظف نفسه ثم اختبارها")
rep = XS.replace_session(cfg, cookies(), 1, live_fn=live)
path = XS.cookie_path(cfg)
check("أول رفع: يُحفظ ملف حساب الموظف مشفّراً ويُختبر تلقائياً", path.exists() and "a" * 40 not in path.read_text()
      and rep["status"] == "ok" and rep["replaced"] and live_calls == ["emp-s1"], rep.get("status"))
check("الحالة محفوظة ومشتركة (للبطاقة والمحرك)", XS.summary("emp-s1")["status"] == "ok")
try:
    XS.replace_session(cfg, cookies(days=60), 1, live_fn=live)
    check("استبدال جلسة قائمة بطلب المالك ⇒ موافقة", False)
    cid = None
except PermissionError as exc:
    cid = next(iter(ledger.pending(1)), None)
    check("استبدال جلسة قائمة بطلب المالك ⇒ موافقة (توجيه مباشر)", "موافقة" in str(exc) and cid, str(exc))
if cid:
    ledger.approve(1, cid, ledger.view(1, cid)["digest"])
    try:
        XS.replace_session(cfg, cookies(days=60), 1, live_fn=live)
        check("بعد موافقة المالك يُستبدل الملف (نفس البصمة، لمرة واحدة)", True)
    except PermissionError as exc:
        check("بعد موافقة المالك يُستبدل الملف (نفس البصمة، لمرة واحدة)", False, str(exc))
from app.db.database import SessionLocal as _SL  # noqa: E402
from app.db.models import AIEmployee as _AE, User as _U  # noqa: E402

with _SL() as _db:          # مالك ثانٍ وحسابه (بلا تبديل هوية الطلب الجارية)
    _db.add(_U(id=2, email="owner2@example.com", password_hash="fixture"))
    _db.flush()
    _db.add(_AE(id="emp-s2", user_id=2, account_username="acc2", mcp_servers_json='["search"]'))
    _db.commit()
theirs = SimpleNamespace(id="emp-s2", user_id=2, account_username="acc2", cookie_label="acc2", platform="x")
for c_, why_ in ((theirs, "موظف مالك آخر"), (SimpleNamespace(**{**vars(theirs), "user_id": 1}), "حساب مالك آخر")):
    try:
        XS.replace_session(c_, cookies(), 1, live_fn=live)
        check(f"{why_} ⇒ مرفوض", False)
    except PermissionError:
        check(f"{why_} ⇒ مرفوض", not XS.cookie_path(theirs).exists())

# ═════════════════════════ 4) الاختبار وأخطاء التفاعل ═════════════════════════
print("4) اختبار الجلسة: الملف + الفحص الحيّ + أخطاء التفاعل الأخيرة")
from app.db.database import SessionLocal  # noqa: E402
from app.db.models import ExecutionLogRecord  # noqa: E402

with SessionLocal() as db:
    db.add(ExecutionLogRecord(employee_id="emp-s1", cycle_id="c1", phase="cycle", success=True, outcome=json.dumps({
        "results": [{"capability": "publish_content", "status": "failed", "error": "تتطلب العملية موافقة المالك. أرسل في الشات: معاينة " + "a" * 32},
                    {"capability": "reply_to_user", "status": "failed", "error": "انتهت مهلة انتظار الرد من سيرفر app/x"},
                    {"capability": "like_post", "status": "failed", "error": "redirected to /i/flow/login"},
                    {"capability": "like_post", "status": "succeeded"}, {"capability": "wait", "status": "succeeded"}]},
        ensure_ascii=False)))
    db.commit()
r = XS.test_session(cfg, live_fn=live)
inter = r["interactions"]
check("أخطاء التفاعل مصنّفة: جلسة، موافقة، مهلة", inter["by_kind"] == {"approval": 1, "timeout": 1, "session": 1}
      and inter["succeeded"] == 1 and inter["failed"] == 3, inter)
check("معرّفات الموافقة لا تظهر في الأمثلة", all("a" * 32 not in e["error"] for e in inter["examples"]))
check("جلسة صالحة مع أخطاء جلسة سابقة ⇒ تنبيه في النصيحة", r["status"] == "ok" and "أخطاء جلسة سابقة" in r["advice"])
LIVE.update(state="logged_out", logged_in=False, handle="")
check("الفحص الحيّ: خرج الحساب ⇒ منتهية مع إرشاد إعادة الرفع", XS.test_session(cfg, live_fn=live)["status"] == "expired")
LIVE.update(state="locked")
check("الفحص الحيّ: مقفل ⇒ locked", XS.test_session(cfg, live_fn=live)["status"] == "locked")
LIVE.update(state="ok", logged_in=True, handle="acc1_new")
r2 = XS.test_session(cfg, live_fn=live)
check("يوزر الحساب تغيّر على X ⇒ صالحة مع تنبيه (لا تُبطل الجلسة)", r2["status"] == "ok" and r2["handle_mismatch"] == "acc1_new")
n = len(live_calls)
XS.save_browser_state = None
from app.aeos.security.sealed import save_browser_state  # noqa: E402

save_browser_state(path, XS.validate_upload.__globals__["_convert_to_playwright_format"](cookies(days=-1))
                   if False else {"cookies": [{"name": "auth_token", "value": "x", "domain": ".x.com", "expires": NOW - 100},
                                              {"name": "ct0", "value": "y", "domain": ".x.com", "expires": NOW + 999}],
                                  "origins": []})
check("auth_token منتهٍ في الملف ⇒ منتهية بلا فتح متصفح", XS.test_session(cfg, live_fn=live)["status"] == "expired"
      and len(live_calls) == n)
path.unlink()
check("لا ملف ⇒ missing", XS.test_session(cfg, live_fn=live)["status"] == "missing")

# ═════════════════════════ 5) آلياً في المحرك ═════════════════════════
print("5) المحرك: فحص قبل الدورة وبعدها بلا موافقات، وإشعار المالك مرة")
from app.aeos.services import employee_data as ED  # noqa: E402

pushes = []
ED._push = lambda uid, text, c=None: pushes.append(text)
why = XS.precheck(cfg, live_fn=live)
check("جلسة معروفة بأنها غير صالحة ⇒ تُتخطى الدورة بسبب واضح", why and "missing" in why, why)
check("وإشعار المالك مرة واحدة", len(pushes) == 1 and "جلسة X" in pushes[0])
XS.precheck(cfg, live_fn=live)
check("الدورة التالية لا تكرر الإشعار", len(pushes) == 1)
save_browser_state(path, XS.validate_upload(cookies()))
time.sleep(0.05)
n = len(live_calls)
check("رُفع ملف جديد بعد آخر فحص ⇒ يُعاد الفحص تلقائياً وتمضي الدورة", XS.precheck(cfg, live_fn=live) is None
      and len(live_calls) == n + 1 and XS.status("emp-s1")["status"] == "ok")
bad_cycle = {"results": [{"capability": "reply_to_user", "status": "failed", "error": "no cookies found for account"}]}
LIVE.update(state="logged_out", logged_in=False, handle="")
XS._last_observe.clear()
check("خطأ جلسة في دورة ⇒ فحص حيّ تلقائي", XS.observe_cycle(cfg, bad_cycle, live_fn=live, background=False)
      and XS.status("emp-s1")["status"] == "expired" and len(pushes) == 2)
check("وخلال 30 دقيقة لا فحص ثانٍ (لا إرهاق للمتصفح)", not XS.observe_cycle(cfg, bad_cycle, live_fn=live, background=False))
check("دورة بلا أخطاء جلسة ⇒ لا فحص", not XS.observe_cycle(cfg, {"results": [
    {"capability": "like_post", "status": "failed", "error": "Timeout waiting"}]}, live_fn=live, background=False))
src = (ROOT / "app" / "aeos" / "runtime" / "manager.py").read_text(encoding="utf-8")
check("مدير التشغيل يستدعي الفحص قبل الدورة وبعدها", "x_session.precheck(config)" in src and "x_session.observe_cycle(config, report)" in src)

# ═════════════════════════ 6) الشات والواجهة ═════════════════════════
print("6) الشات والواجهة")
from app.aeos.services import orchestrator as ORC  # noqa: E402

spec = next(t["function"] for t in ORC.TOOLS if t["function"]["name"] == "employee_session")
check("أداة الشات employee_session (status/test/replace) للمنسّق والموظف نفسه",
      spec["parameters"]["properties"]["action"]["enum"] == ["status", "test", "replace"]
      and "employee_session" in ORC.EMPLOYEE_TOOL_NAMES)
check("الاختبار والحالة من الشات تلقائيان (قراءة فقط)", policy.evaluate("chat.employee_session").decision == policy.Decision.ALLOW)
tools = ORC._Tools(1)
ORC.resolve_employee = lambda name, uid: cfg
rr = tools.employee_session({"employee": "acc1", "action": "replace"})
check("replace من الشات يرشد لرفع الملف من البطاقة ولا يقبل كوكيز في النص", "بطاقة الموظف" in rr["instructions"]
      and "لا تلصق" in rr["instructions"])
from app.aeos.api import routes as R  # noqa: E402

paths = {r.path for r in R.router.routes}
check("واجهة API: الحالة والاختبار وإعادة الرفع لكل موظف", {"/api/aeos/employees/{employee_id}/session",
      "/api/aeos/employees/{employee_id}/session/test"} <= paths or {
      "/employees/{employee_id}/session", "/employees/{employee_id}/session/test"} <= paths, sorted(p for p in paths if "session" in p))
check("بطاقة الموظف تعرض لوحة الجلسة", "XSessionPanel" in (ROOT / "frontend" / "src" / "components" / "AgentsDrawer.jsx").read_text(encoding="utf-8"))
msg = XS.format_report(XS.status("emp-s1"))
check("تقرير الشات: الحالة والكوكيز والفحص الحيّ وأخطاء التفاعل والإرشاد", "جلسة X" in msg and "الفحص الحيّ" in msg
      and "أعد رفع" in msg, msg)

# ═════════════════════════ 7) نفاد رصيد النموذج ═════════════════════════
print("7) نفاد رصيد مزوّد النموذج (402): سبب واضح بدل «لم يجد محتوى»، ولا دورات مهدرة")
from app.core import llm_gateway as GW  # noqa: E402
from app.core.llm_provider import LLMEndpoint  # noqa: E402


class E402(Exception):
    status_code = 402


class FakeClient:
    def __init__(self, fail):
        self.fail = fail
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kw):
        if self.fail:
            raise E402("This request requires more credits")
        return SimpleNamespace(usage=None, choices=[SimpleNamespace(message=SimpleNamespace(content="ok", tool_calls=None))])


ep = LLMEndpoint(provider="openrouter", api_key="k", base_url="https://openrouter.ai/api/v1", model="m",
                 embedding_model="e", image_model="i", max_tokens=100, temperature=0.2)
try:
    GW.chat(ep, [{"role": "user", "content": "x"}], client=FakeClient(True), task="probe")
except Exception:  # noqa: BLE001
    pass
check("استجابة 402 ⇒ علامة «الرصيد نافد» مشتركة", GW.credits_exhausted())
from app.aeos.runtime import manager as MG  # noqa: E402

narr = MG.build_cycle_narrative(SimpleNamespace(account_username="acc1"), {
    "observations": {"trends_count": 3}, "results": [],
    "guard_report": {"rejected": [0], "reasons": {0: "تعذّر تدقيق الحارس (لم يُعِد النموذج حكماً) — الفشل مغلق"}}})
check("ملخص الدورة يذكر نفاد الرصيد لا «لم يجد محتوى»", "رصيد مزوّد النموذج" in narr and "لم يجد محتوى" not in narr, narr)
pushes.clear()
MG._notify_credits(SimpleNamespace(user_id=1, account_username="acc1"))
MG._notify_credits(SimpleNamespace(user_id=1, account_username="acc1"))
check("إشعار المالك مرة واحدة (لا رسالة لكل دورة)", len(pushes) == 1 and "OpenRouter" in pushes[0])
src = (ROOT / "app" / "aeos" / "runtime" / "manager.py").read_text(encoding="utf-8")
check("الدورة تُتخطى بسبب واضح أثناء نفاد الرصيد", '"reason": "llm_credits"' in src)
GW.chat(ep, [{"role": "user", "content": "x"}], client=FakeClient(False), task="probe")
check("أول نداء ناجح بعد الشحن يمسح العلامة فتستأنف الدورات", not GW.credits_exhausted())
narr2 = MG.build_cycle_narrative(SimpleNamespace(account_username="acc1"), {
    "results": [], "guard_report": {"rejected": [0], "reasons": {0: "تعذّر تدقيق الحارس (لم يُعِد النموذج حكماً)"}}})
check("حارس بلا حكم دون نفاد رصيد ⇒ «النموذج لم يُجب» لا «لم يجد محتوى»", "النموذج اللغوي لم يُجب" in narr2, narr2)

# ═════════════════════════ 7b) الإنتاج المفصول ═════════════════════════
print("7b) الإنتاج المفصول: حاوية الـAPI بلا كوكيز ولا متصفح ⇒ كل عمليات الجلسة عبر خدمة المتصفح")
from app.core import service_runtime as SR  # noqa: E402

_env = os.environ.get("MOJ_ROLES")
os.environ["MOJ_ROLES"] = "api"
check("دور api وحده ⇒ بعيد", XS.remote())
for roles_, want_ in (("workers", False), ("browser", False), ("api,workers", False)):
    os.environ["MOJ_ROLES"] = roles_
    check(f"دور {roles_} ⇒ محلي (يملك حجم الكوكيز)", XS.remote() is want_)
os.environ["MOJ_ROLES"] = "api"
calls = []
REMOTE = {"exists": True, "cookies": {"count": 2, "problems": [], "expired": False, "days_left": 20},
          "live": {"state": "ok", "logged_in": True, "handle": "acc1"}, "file_mtime": 123.0}


def fake_xsuite(method, endpoint, **kw):
    calls.append((endpoint, kw))
    if endpoint == "/api/session/check":
        return {"success": True, **REMOTE}
    if endpoint == "/api/cookies/upload":
        return {"success": True, "filename": "acc1.json"}
    if endpoint == "/api/session/labels":
        return {"success": True, "files": [{"label": "acc1", "filename": "acc1.json", "created_at": "x"}]}
    if endpoint == "/api/session/delete":
        return {"success": True, "deleted": True}
    return {"success": False, "message": "?"}


_orig_x = XS._xsuite
XS._xsuite = fake_xsuite
try:
    import app.services.x_bridge as XB  # noqa: E402

    fwd = []
    _orig_api = XB._api_call
    XB._api_call = lambda m, ep, **kw: fwd.append((ep, kw["json"])) or {
        "success": True, "data": {"profile": {"name": "Saud"}, "account": kw["json"]["cookie_label"]}}
    try:
        pres = PX.PlaywrightXMCP().call(__import__("app.aeos.mcp.base", fromlist=["MCPRequest"]).MCPRequest(
            "emp-s1", "read_account_profile", {"handle": "acc1"}, {"cookie_label": "acc1", "server": "playwright_x"}))
    finally:
        XB._api_call = _orig_api
    check("قراءات X من حاوية الـAPI (تحديث الهوية، الاستنساخ…) تُنفَّذ في خدمة المتصفح حيث الكوكيز",
          pres.success and pres.data["profile"]["name"] == "Saud" and fwd and fwd[0][0] == "/api/mcp/playwright_x"
          and fwd[0][1]["tool"] == "read_account_profile" and fwd[0][1]["cookie_label"] == "acc1", (pres, fwd))
    rr = XS.test_session(cfg)
    check("الاختبار من الـAPI يُنفَّذ في خدمة المتصفح (ملف + دخول حيّ)", rr["status"] == "ok"
          and calls[-1][0] == "/api/session/check" and calls[-1][1]["json"]["label"] == "acc1", rr)
    REMOTE["live"] = None
    REMOTE["exists"] = False
    check("لا ملف في حجم الكوكيز ⇒ missing", XS.test_session(cfg)["status"] == "missing")
    REMOTE["exists"] = True
    calls.clear()
    up = XS.store_state("acc1", XS.validate_upload(cookies()), replace=True)
    sent = next(kw for ep, kw in calls if ep == "/api/cookies/upload")
    check("الرفع من الـAPI يُحفظ في حجم الكوكيز عبر خدمة المتصفح (لا داخل حاوية الـAPI)",
          up == "acc1.json" and sent["data"]["label"] == "acc1" and "auth_token" in sent["files"]["file"][1].decode())
    check("قائمة الحسابات والحذف من خدمة المتصفح", XS.list_files()[0]["label"] == "acc1" and XS.delete_state("acc1"))
    XS._xsuite = lambda *a, **k: {"success": False, "message": "سيرفر app/x غير متاح"}
    r_down = XS.test_session(cfg)
    check("خدمة المتصفح متوقفة ⇒ تعذّر الفحص بسبب واضح (لا انهيار)", r_down["status"] == "unknown"
          and "خدمة المتصفح" in r_down["live"]["error"])
    try:
        XS.store_state("acc1", XS.validate_upload(cookies()), replace=True)
        check("رفع والخدمة متوقفة ⇒ خطأ واضح", False)
    except RuntimeError as exc:
        check("رفع والخدمة متوقفة ⇒ خطأ واضح لا نجاح كاذب", "خدمة المتصفح" in str(exc))
finally:
    XS._xsuite = _orig_x
    if _env is None:
        os.environ.pop("MOJ_ROLES", None)
    else:
        os.environ["MOJ_ROLES"] = _env
save_browser_state(path, XS.validate_upload(cookies()))
lc = XS.local_check("acc1", live=False)
check("فحص خدمة المتصفح المحلي: الملف بلا قيم سرّية", lc["exists"] and not lc["cookies"]["problems"]
      and "a" * 40 not in json.dumps(lc) and lc["live"] is None)
check("X Suite تعرض فحص الجلسة والقائمة والحذف بتوكن داخلي", all(
    s in (ROOT / "app" / "x" / "app.py").read_text(encoding="utf-8")
    for s in ("/api/session/check", "/api/session/labels", "/api/session/delete")))

# ═════════════════════════ 7c) الموافقة من مسار متزامن ═════════════════════════
print("7c) طلب موافقة من مسار متزامن (حفظ اسم الوكيل) يصل لحوار الموافقة لا «غير مصرح بها»")
import asyncio  # noqa: E402

from app.main import permission_denied  # noqa: E402

aid = "b" * 32
resp = asyncio.run(permission_denied(None, PermissionError(f"تتطلب العملية موافقة المالك. أرسل في الشات: معاينة {aid}")))
body = json.loads(resp.body)
check("معرّف الموافقة من نص الخطأ (ContextVar لا يعبر خيط المسار المتزامن)", resp.status_code == 403
      and body.get("approval_id") == aid, body)
resp2 = asyncio.run(permission_denied(None, PermissionError("account-owner")))
check("رفض حقيقي يبقى «غير مصرح بها» بلا معرّف", json.loads(resp2.body) == {"detail": "العملية غير مصرح بها"})

# ═════════════════════════ 7d) نموذج تعديل البروفايل ═════════════════════════
print("7d) تطبيق الهوية: انتظار نموذج التعديل فعلاً وتشخيص واضح (لا «لم أجد حقل الاسم» من أول 2.5ث)")
import re as _re  # noqa: E402

import app.x.modules.x_profile as XP  # noqa: E402


class FakeForm:
    def __init__(self, page):
        self.page = page

    @property
    def first(self):
        return self

    def wait_for(self, state="visible", timeout=0):
        self.page.waits.append(timeout)
        if self.page.ready_after > len(self.page.waits) - 1:
            raise TimeoutError("not yet")


class FakePage:
    def __init__(self, ready_after=0, url="https://x.com/settings/profile"):
        self.ready_after, self.url, self.waits, self.gotos = ready_after, url, [], 0

    def locator(self, sel):
        return FakeForm(self)

    def wait_for_timeout(self, ms):
        pass


_og, _oe = XP._goto, XP._ensure_logged_in_or_raise
XP._ensure_logged_in_or_raise = lambda page: None
try:
    def _fake_goto(page, url, **kw):
        page.gotos += 1

    XP._goto = _fake_goto
    pg = FakePage(ready_after=0)
    XP._open_edit_profile(pg)
    check("النموذج يُنتظر فعلاً حتى 30ث (لا مهلة ثابتة 2.5ث)", pg.waits == [30_000] and pg.gotos == 1, pg.waits)
    pg = FakePage(ready_after=1)
    XP._open_edit_profile(pg)
    check("لم يظهر في المحاولة الأولى ⇒ إعادة فتح ثم ينجح", pg.gotos == 2 and len(pg.waits) == 2)
    for url_, want_ in (("https://x.com/account/access", "قفل الحساب"), ("https://x.com/i/flow/login?x=1", "منتهية"),
                        ("https://x.com/settings/profile", "لم يظهر نموذج")):
        try:
            XP._open_edit_profile(FakePage(ready_after=9, url=url_))
            check(f"تشخيص: {want_}", False)
        except RuntimeError as exc:
            check(f"تشخيص واضح عند الفشل: {want_} (ولم يُحفظ شيء)", want_ in str(exc) and "لم يُحفظ شيء" in str(exc), str(exc))
finally:
    XP._goto, XP._ensure_logged_in_or_raise = _og, _oe
src_xp = (ROOT / "app" / "x" / "modules" / "x_profile.py").read_text(encoding="utf-8")
check("أنماط البحث بالدور لم تعد مُهرّبة مرتين (كانت لا تطابق شيئاً)", "\\\\b" not in src_xp
      and _re.compile(r"^Name\b", _re.I).search("Name") and _re.compile(r"^الاسم").search("الاسم"))

# ═════════════════════════ 7e) حد جلسات CloakBrowser ═════════════════════════
print("7e) CloakBrowser رمز 76 (حد جلسات الترخيص): انتظار تحرّر الجلسة بدل فشل فوري")
import cloakbrowser  # noqa: E402

from app.core import stealth_browser as SB  # noqa: E402

_saved_cb = (cloakbrowser.build_launch_options, cloakbrowser.guard_browser,
             os.environ.get("CLOAKBROWSER_LIMIT_RETRY_INTERVAL"), os.environ.get("CLOAKBROWSER_LIMIT_RETRY_SECONDS"))
cloakbrowser.build_launch_options = lambda headless, proxy: {"args": ["--no-sandbox"], "headless": headless}
cloakbrowser.guard_browser = lambda b, o: None
os.environ["CLOAKBROWSER_LIMIT_RETRY_INTERVAL"] = "0"
_E76 = "BrowserType.launch: Target page, context or browser has been closed\n<process did exit: exitCode=76, signal=null>"


class _FB:
    def close(self):
        return None

    def on(self, ev, fn):
        pass


def _cloak_run(fail_times, seconds="300", text=_E76):
    os.environ["CLOAKBROWSER_LIMIT_RETRY_SECONDS"] = seconds
    n = []

    def _launch(**opts):
        n.append(1)
        if len(n) <= fail_times:
            raise RuntimeError(text)
        return _FB()

    try:
        SB._launch_cloak(SimpleNamespace(chromium=SimpleNamespace(launch=_launch)), True, None).close()
        return "ok", len(n)
    except Exception as exc:  # noqa: BLE001
        return str(exc), len(n)


try:
    check("76 مرتين ثم تحرّرت الجلسة ⇒ يُطلق المتصفح وتكمل العملية", _cloak_run(2) == ("ok", 3))
    msg76, _ = _cloak_run(99, "0")
    check("انتهت المهلة ⇒ رسالة واضحة (حد جلسات الترخيص) لا «Target closed»", "مشغولة" in msg76 and "4 دقائق" in msg76, msg76)
    check("المقعد المحلي يتحرّر بعد الفشل (الإطلاق التالي لا ينتظر)", _cloak_run(0) == ("ok", 1))
    crash_msg, crash_n = _cloak_run(1, text="boom <process did exit: exitCode=1, signal=null>")
    check("انهيار حقيقي (رمز آخر) لا يُعاد ولا يُخفى", crash_n == 1 and "boom" in crash_msg)
finally:
    cloakbrowser.build_launch_options, cloakbrowser.guard_browser = _saved_cb[0], _saved_cb[1]
    for _k, _v in (("CLOAKBROWSER_LIMIT_RETRY_INTERVAL", _saved_cb[2]), ("CLOAKBROWSER_LIMIT_RETRY_SECONDS", _saved_cb[3])):
        if _v is None:
            os.environ.pop(_k, None)
        else:
            os.environ[_k] = _v

# ═════════════════════════ 7f) X Intelligence كخادم MCP ═════════════════════════
print("7f) X Intelligence خادم MCP مدمج: أدواته في اللوحة وللمنسّق، بجلسة وكيل الحساب وبوابة الأمان")
from app.aeos.employee import interaction_intel as _II  # noqa: E402
from app.aeos.mcp.base import MCPRequest as _MR  # noqa: E402
from app.aeos.services import system_catalog as _SCAT  # noqa: E402
from app.aeos.services import tools_service as _TS  # noqa: E402

_xi = next(s for s in _SCAT.mcp_overview()["servers"] if s["name"] == "x_intelligence")
check("يظهر في لوحة MCP بأدواته الثلاث فعّالة", _xi["connected"] and [t["name"] for t in _xi["tools"]]
      == ["analyze_post", "analyze_media", "analyze_hashtag"] and not _xi["inactive_tools"], _xi)
_seen = []
_orig_an = _II.analyze_now
_II.analyze_now = lambda c, kind, target: _seen.append((c.config.id, kind, target)) or {
    "ok": True, "data": {"hashtag": target, "topic_title": "قضية تجريبية"}, "confidence": {"score": 0.7},
    "limitations": ["عينة"]}
try:
    with gateway.execution(1, ""):
        rx = _TS.registry().call(_MR(employee_id="", tool="analyze_hashtag", params={"hashtag": "#test"},
                                     context={"server": "x_intelligence", "cookie_label": "acc1"}))
        check("المنسّق: تحليل هاشتاق بحساب يملكه ⇒ بجلسة وكيل الحساب وتقرير مقروء",
              rx.success and _seen[-1] == ("emp-s1", "hashtag", "#test") and "قضية تجريبية" in rx.data["text"], (rx, _seen))
        rx2 = _TS.registry().call(_MR(employee_id="", tool="analyze_media", params={"url": "/app/data/secret.png"},
                                      context={"server": "x_intelligence", "cookie_label": "acc1"}))
        check("مسار ملف محلي مرفوض (بيانات كل المستخدمين في data/)", not rx2.success and "http" in rx2.error, rx2)
        rx3 = _TS.registry().call(_MR(employee_id="", tool="analyze_post", params={"url": "https://x.com/a/status/1"},
                                      context={"server": "x_intelligence", "cookie_label": "acc2"}))
        check("حساب مالك آخر ⇒ لا تحليل", not rx3.success and len(_seen) == 1, rx3)
finally:
    _II.analyze_now = _orig_an

# ═════════════════════════ 7g) فيديو الموضوع كخادم MCP ═════════════════════════
print("7g) فيديو الموضوع خادم MCP مدمج: في اللوحة مفعّلاً، والمعاينة بجلسة وكيل الحساب بلا نشر")
from app.aeos.employee import topic_video as _TVM  # noqa: E402

_tv = next(s for s in _SCAT.mcp_overview()["servers"] if s["name"] == "topic_video")
check("يظهر في لوحة MCP مفعّلاً بأداته الفعّالة", _tv["enabled"] and _tv["connected"]
      and [t["name"] for t in _tv["tools"]] == ["find_topic_video"] and _tv["coordinator_tools"] == ["find_topic_video"], _tv)
_calls_tv = []
_orig_find = _TVM.find


def _fake_find(c, text, topic="", params=None, fit_text=None, preview=False):
    _calls_tv.append((c.config.id, text, topic, preview))
    c.scratch["topic_video"] = {"picked": {"source": "x"}, "trail": ["x: 3 مرشّحاً"]}
    return {"source": "x", "mode": "upload", "handle": "@civil", "tweet_url": "https://x.com/civil/status/9",
            "media_url": "https://video.twimg.com/v.mp4", "text_suffix": "\n🎥 @civil", "seconds": 30}


_TVM.find = _fake_find
try:
    with gateway.execution(1, ""):
        rv = _TS.registry().call(_MR(employee_id="", tool="find_topic_video",
                                     params={"text": "حريق كبير في الباحة", "topic": "حريق"},
                                     context={"server": "topic_video", "cookie_label": "acc1"}))
        check("المنسّق: معاينة فيديو بحساب يملكه ⇒ بجلسة وكيل الحساب، preview=True، وتقرير يذكر المصدر والنسبة",
              rv.success and _calls_tv[-1] == ("emp-s1", "حريق كبير في الباحة", "حريق", True)
              and "@civil" in rv.data["text"] and "لم يُنشر شيء" in rv.data["text"], (rv, _calls_tv))
        rv2 = _TS.registry().call(_MR(employee_id="", tool="find_topic_video", params={"text": "x"},
                                      context={"server": "topic_video", "cookie_label": "acc2"}))
        check("حساب مالك آخر ⇒ لا بحث", not rv2.success and len(_calls_tv) == 1, rv2)
finally:
    _TVM.find = _orig_find

# ═════════════════════════ 8) حذف الوكيل ═════════════════════════
print("8) حذف الوكيل: سبب واضح بدل «employee not found»")
from fastapi import HTTPException  # noqa: E402

me = SimpleNamespace(id=1)
check("وكيل حُذف أصلاً ⇒ الحذف متكرر بلا خطأ", R.deletion_access(None, me) == "missing")
check("وكيلي ⇒ يُحذف", R.deletion_access(SimpleNamespace(user_id=1, account_username="acc1", cookie_label="acc1"), me) == "own")
check("وكيل قديم بلا مالك وحسابه لي وحدي ⇒ يُنسب لي ثم يُحذف", R.deletion_access(
    SimpleNamespace(user_id=None, account_username="acc1", cookie_label="acc1"), me) == "claim")
for cfg_, why_ in ((SimpleNamespace(user_id=2, account_username="acc2", cookie_label="acc2"), "وكيل مالك آخر"),
                   (SimpleNamespace(user_id=None, account_username="acc2", cookie_label="acc2"), "وكيل بلا مالك على حساب مالك آخر")):
    try:
        R.deletion_access(cfg_, me)
        check(f"{why_} ⇒ 404 بلا كشف الوجود وبسبب مفهوم", False)
    except HTTPException as exc:
        check(f"{why_} ⇒ 404 بلا كشف الوجود وبسبب مفهوم", exc.status_code == 404 and "مالكه" in exc.detail
              and "acc2" not in exc.detail, exc.detail)

print()
if FAILED:
    print(f"❌ {len(FAILED)} فشل")
    sys.exit(1)
print("✅ كل فحوص جلسة X نجحت")
