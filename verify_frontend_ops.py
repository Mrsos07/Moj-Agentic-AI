"""Frontend operations (P1-14), on a disposable PostgreSQL.

Part A (API): approvals screen endpoints — pending with exact preview + expiry, reject, approve with the request
digest, decision history from the audit chain, owner isolation; campaign task state carries step ids/errors for safe
retry; non-admin usage response exposes limits and own budget only.
Part B (real browser, isolated): backend on :8123 (api role, temp DB, throw-away keys) + Vite on :3123 → Chromium:
RTL document, user menu → Approvals drawer (role=dialog, focus moved in, item shown with countdown, reject →
gone + history «رفضت», Esc closes), pending-approval gate (a sensitive request waits in a dialog: approve →
the same request completes, reject → cancelled and not executed, approval from another screen → completes), Usage drawer (limits visible), execution log campaign steps with link + failure
reason + retry button, and reconnect: backend stopped → composer shows the reconnect notice → backend back → gone.
"""
from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent
from cryptography.fernet import Fernet  # noqa: E402

KEYS = {"JWT_SECRET_KEY": secrets.token_urlsafe(48), "ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "AGENT_SECURITY_KEY": secrets.token_urlsafe(48), "INTERNAL_CALLBACK_SECRET": secrets.token_urlsafe(48)}
os.environ.update(KEYS)

from app.db.testing import bind_app, temp_database  # noqa: E402

engine = temp_database()
bind_app(engine)
DB_URL = engine.url.render_as_string(hide_password=False)
from scripts.security_fixture import setup  # noqa: E402

from app.aeos.security import gateway as _gw  # noqa: E402

# the fixture binds the principal for this thread: unbind after each so requests carry their own owner
_gw.current.reset(setup(81, [("f1", "alpha")], create_db=False))
_gw.current.reset(setup(82, [("f2", "beta")], create_db=False))

from starlette.testclient import TestClient  # noqa: E402

from app.aeos.security import ledger  # noqa: E402
from app.auth.security import create_access_token  # noqa: E402
from app.db import database  # noqa: E402
from app.db.models import User  # noqa: E402
from app.main import app  # noqa: E402

FAILED = []


def check(name, cond, detail=""):
    print(("  ✅ " if cond else "  ❌ ") + name + (f"  — {detail}" if detail and not cond else ""))
    if not cond:
        FAILED.append(name)


def headers(uid):
    db = database.SessionLocal()
    email = db.get(User, uid).email
    db.close()
    return {"Authorization": f"Bearer {create_access_token({'sub': str(uid), 'email': email})}"}


def request_approval(owner, text):
    try:
        ledger.decide(owner, "f1", "conv-1", "x.post", {"text": text, "account": "alpha"}, "corr", True)
    except PermissionError:
        pass


c = TestClient(app)
H81, H82 = headers(81), headers(82)

print("A1) pending approvals with exact preview and expiry")
request_approval(81, "تغريدة تحتاج موافقة")
request_approval(81, "تغريدة ثانية")
r = c.get("/api/agent-security/approvals/pending", headers=H81).json()
items = r["items"]
check("both pending requests listed", len(items) == 2, len(items))
first = items[0]
check("preview shows agent/action/arguments", first["action"] == "x.post" and "text" in first["arguments"])
check("expiry in the future (≤ TTL)", 0 < first["expires"] - time.time() <= r["ttl_seconds"] + 1)
check("another user sees none of them", c.get("/api/agent-security/approvals/pending", headers=H82).json()["items"] == [])

print("A2) reject / approve / history")
check("other user cannot reject it", c.post(f"/api/agent-security/approvals/{first['id']}/reject", headers=H82).status_code == 404)
check("owner rejects", c.post(f"/api/agent-security/approvals/{first['id']}/reject", headers=H81).json() == {"rejected": True})
check("rejected request is gone", all(i["id"] != first["id"] for i in
                                      c.get("/api/agent-security/approvals/pending", headers=H81).json()["items"]))
second = [i for i in c.get("/api/agent-security/approvals/pending", headers=H81).json()["items"]][0]
check("approve with a wrong digest is refused",
      c.post(f"/api/agent-security/approvals/{second['id']}/approve", json={"digest": "0" * 64}, headers=H81).status_code == 404)
check("approve with the request digest works",
      c.post(f"/api/agent-security/approvals/{second['id']}/approve", json={"digest": second["digest"]}, headers=H81).status_code == 200)
hist = c.get("/api/agent-security/approvals/history", headers=H81).json()["items"]
decisions = [h["decision"] for h in hist]
check("history has requested, rejected and approved", {"requested", "rejected", "approved"} <= set(decisions), decisions)
check("history is the owner's only", c.get("/api/agent-security/approvals/history", headers=H82).json()["items"] == [])

print("A3) campaign task state + usage for a non-admin")
from app.services import task_checkpoints as TC  # noqa: E402

TC.mirror("wf_ui_1", "campaign", 81, title="حملة «اختبار»", session_id=None, status="partial", phase="campaign",
          detail="نُفّذ 1 من 2", progress=100, finished=True,
          state={"steps": [{"id": "st_ok", "handle": "alpha", "status": "SUCCEEDED", "url": "https://x.com/alpha/status/1"},
                           {"id": "st_bad", "handle": "beta", "status": "FAILED", "url": None,
                            "error": "انتهت صلاحية الكوكيز", "attempts": 3}]})
snap = TC.snapshot(81) if hasattr(TC, "snapshot") else None
src = (ROOT / "app/aeos/services/workflows.py").read_text(encoding="utf-8")
check("workflow mirror sends step id and error to the UI", '"id": s.id' in src and '"error": (s.error' in src)
u = c.get("/api/aeos/llm-usage", headers=H81).json()
check("non-admin usage: own data + limits, no other tenants", "limits" in u and "mine" in u and "by_tenant" not in u, list(u))

print("B) real browser against an isolated backend + Vite")
env = {**os.environ, **KEYS, "DATABASE_URL": DB_URL, "MOJ_ROLES": "api", "AEOS_RUNTIME": "durable",
       "XSUITE_URL": "http://127.0.0.1:9", "LOGINX_URL": "http://127.0.0.1:9", "IDENTITY_URL": "http://127.0.0.1:9",
       "BIND_HOST": "127.0.0.1", "PYTHONUTF8": "1", "ALLOWED_ORIGINS": "http://127.0.0.1:3123,http://localhost:3123"}
py = sys.executable
backend_cmd = [py, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8123", "--log-level", "warning"]
logs = open(ROOT / "backups" / "verify_frontend_ops.log", "w", encoding="utf-8") if (ROOT / "backups").exists() else subprocess.DEVNULL
backend = subprocess.Popen(backend_cmd, cwd=ROOT, env=env, stdout=logs, stderr=subprocess.STDOUT)
npx = "npx.cmd" if os.name == "nt" else "npx"
vite = subprocess.Popen([npx, "vite", "--port", "3123", "--strictPort", "--host", "127.0.0.1"], cwd=ROOT / "frontend",
                        env={**os.environ, "BACKEND_PORT": "8123"}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def wait_http(url, timeout=90):
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(url, timeout=3) as resp:
                if resp.status < 500:
                    return True
        except Exception:  # noqa: BLE001
            time.sleep(1)
    return False


try:
    check("isolated backend up", wait_http("http://127.0.0.1:8123/health"))
    check("isolated Vite up", wait_http("http://127.0.0.1:3123/"))
    request_approval(81, "طلب يظهر في المتصفح")
    token = H81["Authorization"].split()[1]
    db = database.SessionLocal()
    user81 = db.get(User, 81)
    user_json = json.dumps({"id": 81, "email": user81.email, "username": getattr(user81, "username", "u81")})
    db.close()

    from playwright.sync_api import sync_playwright  # noqa: E402

    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=True)
        except Exception:  # noqa: BLE001 - bundled Chromium not downloaded: use the installed Chrome
            browser = p.chromium.launch(headless=True, channel="chrome")
        page = browser.new_page(locale="ar-SA")
        page.goto("http://127.0.0.1:3123/")
        page.evaluate("([t, u]) => { localStorage.setItem('token', t); localStorage.setItem('user', u) }", [token, user_json])
        page.goto("http://127.0.0.1:3123/chat")
        page.wait_for_load_state("networkidle")
        check("document is RTL Arabic", page.evaluate("document.documentElement.dir") == "rtl"
              and page.evaluate("document.documentElement.lang").startswith("ar"),
              page.evaluate("[document.documentElement.dir, document.documentElement.lang]"))
        page.wait_for_timeout(1500)

        page.evaluate("window.dispatchEvent(new CustomEvent('mwj:open_approvals'))")
        dlg = page.get_by_role("dialog", name="الموافقات")
        dlg.wait_for(state="visible", timeout=10000)
        check("approvals drawer is an accessible dialog", dlg.is_visible())
        page.wait_for_timeout(600)
        check("focus moved into the drawer", page.evaluate("document.activeElement?.getAttribute('aria-label')") == "الموافقات")
        page.get_by_text("طلب يظهر في المتصفح").wait_for(timeout=15000)
        check("pending request shows the exact text to be posted", page.get_by_text("طلب يظهر في المتصفح").is_visible())
        check("countdown to expiry shown", page.locator("[aria-label^='تنتهي صلاحية الطلب']").count() >= 1)
        dlg.get_by_role("button", name="رفض").first.click()
        page.get_by_text("رُفض الطلب ولن يُنفَّذ.").wait_for(timeout=10000)
        check("reject gives a clear confirmation", True)
        dlg.get_by_role("tab", name="سجل القرارات").click()
        check("history shows the refusal", dlg.get_by_text("رفضت").first.is_visible())
        page.keyboard.press("Escape")
        page.wait_for_timeout(500)
        # a role locator no longer matches a hidden dialog — read the element itself
        check("Esc closes the drawer",
              page.locator("aside[role='dialog'][aria-label='الموافقات']").get_attribute("aria-hidden") == "true")

        print("B2) a sensitive UI action stays pending, then completes on approval / is cancelled on refusal")
        convs = [c.post("/api/conversations/ensure", headers=H81, json={"session_id": f"gate-{i}"}).json()["conversation"]["id"]
                 for i in range(3)]
        exists = lambda cid: c.get(f"/api/conversations/{cid}", headers=H81).status_code == 200  # noqa: E731
        start_op = """async (url) => {
            const src = await (await fetch('/src/approvalGate.js')).text()
            const { default: axios } = await import(src.match(/from\\s+["'](\\/node_modules\\/\\.vite\\/deps\\/axios\\.js[^"']*)["']/)[1])
            window.__op = axios.delete(url).then((r) => ({ ok: true, status: r.status }),
              (e) => ({ ok: false, status: e?.response?.status, rejected: !!e.approvalRejected, detail: e?.response?.data?.detail }))
        }"""
        gate = page.get_by_role("dialog", name="عملية معلّقة بانتظار موافقتك")
        page.evaluate(start_op, f"/api/conversations/{convs[0]}")
        gate.wait_for(timeout=15000)
        gate.get_by_text("conversation.delete").wait_for(timeout=10000)
        check("pending dialog shows the exact action and arguments",
              str(convs[0]) in gate.locator("pre").inner_text(), gate.inner_text()[:200])
        check("nothing executed while pending", exists(convs[0]))
        gate.get_by_role("button", name="موافقة وتنفيذ").click()
        r = page.evaluate("window.__op")
        check("approve → the same operation completes (no manual retry)", r.get("ok") and r.get("status") == 200, r)
        check("the conversation is really deleted", not exists(convs[0]))
        check("dialog closes after the decision", gate.count() == 0)

        page.evaluate(start_op, f"/api/conversations/{convs[1]}")
        gate.get_by_role("button", name="رفض").wait_for(timeout=15000)
        gate.locator("pre").wait_for(timeout=10000)
        gate.get_by_role("button", name="رفض").click()
        r = page.evaluate("window.__op")
        check("reject → the operation is cancelled with a clear reason",
              not r.get("ok") and r.get("rejected") and "رُفضت" in (r.get("detail") or ""), r)
        check("rejected operation did not execute", exists(convs[1]))
        check("no pending request left on the server",
              c.get("/api/agent-security/approvals/pending", headers=H81).json()["items"] == [])

        page.evaluate(start_op, f"/api/conversations/{convs[2]}")
        gate.locator("pre").wait_for(timeout=15000)
        pid = c.get("/api/agent-security/approvals/pending", headers=H81).json()["items"][0]
        c.post(f"/api/agent-security/approvals/{pid['id']}/approve", headers=H81, json={"digest": pid["digest"]})
        r = page.evaluate("window.__op")
        check("approved from another screen → the pending operation completes", r.get("ok"), r)
        check("…and really executed", not exists(convs[2]))

        page.evaluate("window.dispatchEvent(new CustomEvent('mwj:open_usage'))")
        usage = page.get_by_role("dialog", name="الاستخدام والتكلفة")
        usage.get_by_text("الحدود المسموح بها").wait_for(timeout=10000)
        check("usage drawer shows limits and budget", usage.get_by_text("الميزانية اليومية").is_visible())
        page.keyboard.press("Escape")

        page.evaluate("window.dispatchEvent(new CustomEvent('mwj:open_activity'))")
        log = page.get_by_role("complementary", name="سجل التنفيذ")
        log.get_by_text("@beta").first.wait_for(timeout=15000)
        check("campaign steps listed per account", log.get_by_text("@alpha").first.is_visible())
        check("successful step links to the post", log.get_by_role("link", name="الرابط").count() >= 1)
        check("failure reason shown", log.get_by_text("السبب: انتهت صلاحية الكوكيز").first.is_visible())
        check("safe retry offered for the failed step", log.get_by_role("button", name="إعادة هذه الخطوة").count() == 1)
        check("compensation offered for a finished campaign with posts",
              log.get_by_role("button", name="التراجع (حذف المنشورات)").count() == 1)
        unnamed = page.evaluate("""() => [...document.querySelectorAll('button')].filter(b => b.offsetParent &&
              !(b.getAttribute('aria-label') || b.textContent.trim() || b.title)).length""")
        check("every visible button has an accessible name", unnamed == 0, unnamed)
        page.keyboard.press("Escape")

        backend.kill()
        backend.wait(10)
        notice = page.get_by_text("جارٍ إعادة الاتصال بالخادم")
        notice.wait_for(timeout=90000)
        check("backend down → composer shows the reconnect notice", notice.is_visible())
        backend = subprocess.Popen(backend_cmd, cwd=ROOT, env=env, stdout=logs, stderr=subprocess.STDOUT)
        notice.wait_for(state="hidden", timeout=120000)
        check("backend back → reconnected automatically (notice gone)", not notice.is_visible())
        browser.close()
finally:
    for proc in (backend, vite):
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
            else:
                proc.kill()
        except Exception:  # noqa: BLE001
            pass

print("\n" + ("✅ كل الفحوص نجحت" if not FAILED else f"❌ فشل {len(FAILED)}: {FAILED}"))
sys.exit(1 if FAILED else 0)
