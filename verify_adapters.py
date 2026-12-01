"""Adapter contracts (P1-11): schemas, versioning/negotiation, approvals, idempotency receipts, partial success,
retries only for reads, breaker, rate limit, contract violations (response shape changed), dead letters, and the
real wiring: Telegram replies (duplicate webhook delivery), X Suite writes, MCP per-server breaker, n8n webhook.
Disposable PostgreSQL; no network (HTTP is faked)."""
from __future__ import annotations

import asyncio
import os
import sys
from types import SimpleNamespace

sys.stdout.reconfigure(encoding="utf-8")
os.environ.update(ADAPTER_BREAKER_FAILURES="3", ADAPTER_BREAKER_OPEN_SECONDS="1", ADAPTER_MAX_RETRIES="2")

from app.db.testing import bind_app, temp_database  # noqa: E402

bind_app(temp_database())
from scripts.security_fixture import setup  # noqa: E402

setup(51, [("a1", "alpha")], create_db=False)

from app.core import adapters as A  # noqa: E402
from app.services import shared_state as SS  # noqa: E402

FAILED = []


def check(name, cond, detail=""):
    print(("  ✅ " if cond else "  ❌ ") + name + (f"  — {detail}" if detail and not cond else ""))
    if not cond:
        FAILED.append(name)


def raises(exc, fn):
    try:
        fn()
    except exc as e:
        return e
    except Exception as e:  # noqa: BLE001
        return f"wrong: {type(e).__name__}: {e}"
    return None


A.register(A.AdapterSpec(name="demo", version="2.1", capabilities=["send", "read"], operations={
    "send": A.Operation(input={"type": "object", "required": ["to", "text"], "additionalProperties": False,
                               "properties": {"to": {"type": "string"}, "text": {"type": "string", "maxLength": 10}}},
                        output={"type": "object", "required": ["id"], "properties": {"id": {"type": "integer"}}},
                        effect="external_write", idempotent=False, approval="explicit"),
    "read": A.Operation(input={"type": "object"}, output={"type": "object", "required": ["items"],
                                                          "properties": {"items": {"type": "array"}}},
                        rate_per_min=3),
}))
calls = []

print("1) schemas, negotiation, approval")
check("unknown op is refused", isinstance(raises(A.AdapterUnsupported, lambda: A.negotiate("demo", "nope")),
                                          A.AdapterUnsupported))
check("min_version above the adapter is refused",
      isinstance(raises(A.AdapterUnsupported, lambda: A.negotiate("demo", "send", "3.0")), A.AdapterUnsupported))
check("compatible min_version accepted", A.negotiate("demo", "send", "2.0").effect == "external_write")
e = raises(A.AdapterInputError, lambda: A.invoke("demo", "send", {"to": "x", "text": "much too long text"},
                                                 approved=True, impl=lambda **k: calls.append(k)))
check("input violating the schema is refused before any call", isinstance(e, A.AdapterInputError) and not calls, e)
e = raises(A.AdapterInputError, lambda: A.invoke("demo", "send", {"to": "x", "text": "hi", "extra": 1},
                                                 approved=True, impl=lambda **k: calls.append(k)))
check("unexpected field refused (additionalProperties: false)", isinstance(e, A.AdapterInputError))
e = raises(A.AdapterApprovalRequired, lambda: A.invoke("demo", "send", {"to": "x", "text": "hi"},
                                                       impl=lambda **k: {"id": 1}))
check("external effect without approval is refused", isinstance(e, A.AdapterApprovalRequired))

print("2) idempotency receipts")
n = {"c": 0}


def send(to, text, _timeout):
    n["c"] += 1
    return {"id": 42}


r1 = A.invoke("demo", "send", {"to": "u", "text": "hi"}, approved=True, idempotency_key="k1", impl=send)
r2 = A.invoke("demo", "send", {"to": "u", "text": "hi"}, approved=True, idempotency_key="k1", impl=send)
check("same key twice → one external call, stored result returned", r1 == r2 == {"id": 42} and n["c"] == 1, n)


def boom(to, text, _timeout):
    raise ConnectionError("reset after sending")


e = raises(ConnectionError, lambda: A.invoke("demo", "send", {"to": "u", "text": "x"}, approved=True,
                                             idempotency_key="k2", impl=boom))
check("write that raised is not retried", isinstance(e, ConnectionError))
e = raises(A.AdapterDuplicate, lambda: A.invoke("demo", "send", {"to": "u", "text": "x"}, approved=True,
                                                idempotency_key="k2", impl=send))
check("its key is UNKNOWN → repeat refused (verify first)", isinstance(e, A.AdapterDuplicate), e)


def refuse(to, text, _timeout):
    raise A.AdapterRejected("400 bad chat")


raises(A.AdapterRejected, lambda: A.invoke("demo", "send", {"to": "u", "text": "y"}, approved=True,
                                           idempotency_key="k3", impl=refuse))
before = n["c"]
A.invoke("demo", "send", {"to": "u", "text": "y"}, approved=True, idempotency_key="k3", impl=send)
check("definite rejection (FAILED) may run again with the same key", n["c"] == before + 1)
SS.put("adapter_receipt", A._receipt_key("demo", "send", "k4"), {"status": "IN_PROGRESS"})
e = raises(A.AdapterDuplicate, lambda: A.invoke("demo", "send", {"to": "u", "text": "z"}, approved=True,
                                                idempotency_key="k4", impl=send))
check("in-progress key from another worker is refused", isinstance(e, A.AdapterDuplicate))
out = A.invoke("demo", "send", {"to": "u", "text": "p"}, approved=True, idempotency_key="k5",
               impl=lambda to, text, _timeout: {"id": 7, "partial": True, "done": [1], "failed": [2]})
rec = SS.get("adapter_receipt", A._receipt_key("demo", "send", "k5"))
check("partial success kept as PARTIAL with its result", rec["status"] == "PARTIAL" and rec["result"]["done"] == [1])

print("3) reads: retry with backoff; rate limit; response shape change")
A.reset_for_tests()
seq = [ConnectionError("blip"), {"items": [1]}]
out = A.invoke("demo", "read", {}, impl=lambda _timeout: (lambda s: (_ for _ in ()).throw(s)
                                                          if isinstance(s, Exception) else s)(seq.pop(0)))
check("transient read error retried", out == {"items": [1]} and A._guards["demo"].counters["retried"] == 1)
A.invoke("demo", "read", {}, impl=lambda _timeout: {"items": []})
A.invoke("demo", "read", {}, impl=lambda _timeout: {"items": []})
e = raises(A.AdapterUnavailable, lambda: A.invoke("demo", "read", {}, impl=lambda _timeout: {"items": []}))
check("rate limit per minute enforced", isinstance(e, A.AdapterUnavailable), e)
A.reset_for_tests()
e = raises(A.AdapterContractError, lambda: A.invoke("demo", "read", {}, impl=lambda _timeout: {"rows": []}))
check("changed response shape → contract violation", isinstance(e, A.AdapterContractError))
check("contract violation dead-lettered", any(d["kind"] == "contract_violation" for d in A.dead_letters()))

print("4) circuit breaker")
A.reset_for_tests()
os.environ["ADAPTER_MAX_RETRIES"] = "0"
for _ in range(3):
    raises(ConnectionError, lambda: A.invoke("demo", "read", {}, impl=lambda _timeout: (_ for _ in ()).throw(
        ConnectionError("down"))))
check("3 failures open the breaker", A._guards["demo"].state() == "open")
hit = []
e = raises(A.AdapterUnavailable, lambda: A.invoke("demo", "read", {}, impl=lambda _timeout: hit.append(1)))
check("open breaker does not call the service", isinstance(e, A.AdapterUnavailable) and not hit)
import time  # noqa: E402

time.sleep(1.1)
A._guards["demo"].calls.clear()          # the 3 failures used this op's 3/min rate window
A.invoke("demo", "read", {}, impl=lambda _timeout: {"items": []})
check("half-open trial success closes it", A._guards["demo"].state() == "closed")
os.environ["ADAPTER_MAX_RETRIES"] = "2"

print("5) dead letters never keep secrets")
A.dead_letter("demo", "send", {"bot_token": "123:SECRET", "text": "hi", "nested": {"password": "p"}}, "err")
dl = [d for d in A.dead_letters() if d["op"] == "send" and d["error"] == "err"][0]
check("secrets redacted in the DLQ", dl["params"]["bot_token"] == "***" and dl["params"]["nested"]["password"] == "***")

print("6) Telegram wiring: a re-delivered update does not send the reply twice")
from app.services import telegram_service as TS  # noqa: E402

sent = []


class FakeSession:
    def post(self, url, json=None, **kw):
        sent.append(json)
        return SimpleNamespace(status_code=200, ok=True, json=lambda: {"ok": True, "result": {"message_id": 99}})


A._session_local.s = FakeSession()
svc = TS.TelegramService()
svc._send_message("1:abc", "555", "reply", idempotency_key="reply:1:1001")
svc._send_message("1:abc", "555", "reply", idempotency_key="reply:1:1001")
check("one Telegram message for the same update", len(sent) == 1, len(sent))
svc._send_message("1:abc", "555", "reply 2", idempotency_key="reply:1:1002")
check("next update sends normally", len(sent) == 2)
e = raises(ValueError, lambda: svc._send_message("1:abc", "not-a-chat", "x"))
check("invalid chat id refused by the contract (no request)", isinstance(e, ValueError) and len(sent) == 2)


class Refusing:
    def post(self, url, json=None, **kw):
        return SimpleNamespace(status_code=403, ok=False, json=lambda: {"ok": False, "description": "blocked"})


A._session_local.s = Refusing()
e = raises(ValueError, lambda: svc._send_message("1:abc", "555", "x", idempotency_key="reply:1:1003"))
check("Telegram 403 → clear error, dead-lettered as rejected",
      isinstance(e, ValueError) and any(d["kind"] == "rejected" and d["adapter"] == "telegram"
                                        for d in A.dead_letters()))

print("7) X Suite wiring")
from app.services import x_bridge as XB  # noqa: E402

seen = []
XB._api_call = lambda method, endpoint, **kw: (seen.append((endpoint, kw.get("json"))) or {"success": True})
check("valid post passes the contract", XB.post_tweet(cookie_label="acct", text="hello") == {"success": True})
bad = XB.like(cookie_label="acct", tweet_url="javascript:alert(1)")
check("invalid URL refused before X Suite is called", bad["success"] is False and len(seen) == 1, bad)
XB._api_call = lambda method, endpoint, **kw: {"ok": 1}
e = raises(A.AdapterContractError, lambda: XB.like(cookie_label="acct", tweet_url="https://x.com/a/status/1"))
check("X Suite answer without 'success' = contract violation", isinstance(e, A.AdapterContractError))
check("X adapter declares its write ops as security-gateway approved, non-idempotent",
      all(o.approval == "security_gateway" and not o.idempotent for o in A.spec("x").operations.values()))

print("8) MCP wiring: one breaker per server")
from app.aeos.mcp.base import IMCPServer, MCPRequest, MCPResponse  # noqa: E402
from app.aeos.mcp.registry import MCPRegistry  # noqa: E402
from app.aeos.security import gateway  # noqa: E402


class Broken(IMCPServer):
    name = "brokensrv"
    tools = ["t_broken"]

    def call(self, request):
        raise RuntimeError("server crashed")


class Fine(IMCPServer):
    name = "finesrv"
    tools = ["t_fine"]

    def call(self, request):
        return MCPResponse.ok(v=1)


reg = MCPRegistry()
reg.register(Broken())
reg.register(Fine())
gateway.mcp = lambda server, request: None
with gateway.execution(51, "a1"):
    for _ in range(3):
        reg.call(MCPRequest(employee_id="a1", tool="t_broken"))
    r = reg.call(MCPRequest(employee_id="a1", tool="t_broken"))
    ok = reg.call(MCPRequest(employee_id="a1", tool="t_fine"))
check("failing MCP server's breaker opens (fast refusal)", "متوقف مؤقتاً" in r.error, r.error)
check("other MCP servers are unaffected", ok.success)
check("per-server breaker visible in health", A.health()["mcp"]["targets"]["brokensrv"]["breaker"] == "open")

print("9) webhook wiring")
from app.services.webhook_service import WebhookService  # noqa: E402

os.environ["N8N_WEBHOOK_SIGNING_KEY"] = "k" * 40
ws = WebhookService()
ws.webhook_url = "https://hooks.example.invalid/n8n"


class Resp:
    status_code = 410

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


ws.client = SimpleNamespace(stream=lambda *a, **k: Resp())
gateway.api_decision = lambda *a, **k: None
with gateway.execution(51, "a1"):
    e = None
    try:
        asyncio.run(ws._post({"type": "message", "user_id": 51, "text": "hi"}))
    except A.AdapterRejected as exc:
        e = exc
check("webhook 410 → rejected (not retried), dead-lettered", e is not None and any(
    d["adapter"] == "webhook" and d["kind"] == "rejected" for d in A.dead_letters()))

print("10) health report")
h = A.health()
check("all platform adapters reported with version and ops", all(k in h for k in ("x", "telegram", "mcp", "webhook"))
      and h["telegram"]["operations"]["send_message"]["approval"] == "owner_configured")

print("\n" + ("✅ كل الفحوص نجحت" if not FAILED else f"❌ فشل {len(FAILED)}: {FAILED}"))
sys.exit(1 if FAILED else 0)
