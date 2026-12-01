"""LLM gateway and FinOps (P1-10) — scripted fake provider (no network, no spend) + disposable PostgreSQL ledger.

Covers: usage ledger (tokens, estimated vs actual cost, latency, agent/cycle/tenant attribution), daily budgets
(global/tenant/agent; shared across processes through the ledger), RPM limit, retry with backoff on 429/5xx,
no retry for non-idempotent calls or permanent errors, fallback model, circuit breaker open → half-open → closed,
task routing (system model only, never a user's own model), output-token cap, opt-in per-user cache,
and the provider integration (budget stop propagates; other failures stay an empty answer).
"""
from __future__ import annotations

import os
import sys
import time
from types import SimpleNamespace

sys.stdout.reconfigure(encoding="utf-8")
for k in list(os.environ):
    if k.startswith(("LLM_BUDGET_", "LLM_ROUTE_", "LLM_RPM", "LLM_TPM", "LLM_TENANT_RPM", "LLM_FALLBACK")):
        os.environ.pop(k)
os.environ.update(LLM_BREAKER_FAILURES="3", LLM_BREAKER_OPEN_SECONDS="1", LLM_MAX_RETRIES="2",
                  LLM_BUDGET_CACHE_SECONDS="0", LLM_PRICE_IN_PER_M="1", LLM_PRICE_OUT_PER_M="2")

from app.db.testing import bind_app, temp_database  # noqa: E402

bind_app(temp_database())

from app.core import llm_gateway as GW  # noqa: E402
from app.core import llm_provider as LP  # noqa: E402
from app.core.llm_provider import LLMEndpoint  # noqa: E402
from app.db import database  # noqa: E402
from app.db.models import LLMUsage  # noqa: E402

FAILED = []


def check(name, cond, detail=""):
    print(("  ✅ " if cond else "  ❌ ") + name + (f"  — {detail}" if detail and not cond else ""))
    if not cond:
        FAILED.append(name)


def ep(model, provider="openrouter", key="k"):
    return LLMEndpoint(provider=provider, api_key=key, base_url="https://example.invalid/v1", model=model,
                       embedding_model="e", image_model="i", max_tokens=800, temperature=0.7)


class HTTPErr(Exception):
    def __init__(self, code, retry_after=None):
        super().__init__(f"HTTP {code}")
        self.status_code = code
        self.response = SimpleNamespace(status_code=code, headers={"retry-after": retry_after} if retry_after else {})


class Fake:
    """``chat.completions.create`` that plays a script: an Exception instance raises, a str answers."""

    def __init__(self, script=None, cost=None):
        self.script, self.cost, self.calls = list(script or []), cost, []
        self.chat = self
        self.completions = self

    def create(self, **kw):
        self.calls.append(kw)
        step = self.script.pop(0) if self.script else "ok"
        if isinstance(step, Exception):
            raise step
        usage = SimpleNamespace(prompt_tokens=100, completion_tokens=50, cost=self.cost)
        return SimpleNamespace(usage=usage, choices=[SimpleNamespace(message=SimpleNamespace(content=step,
                                                                                            tool_calls=None))])


clients = {}
GW._client_for = lambda endpoint, cache=None: clients.setdefault(endpoint.model, Fake())
SYSTEM = ep("sys/model")
LP.resolve_llm = lambda model=None, **_kw: ep(model) if model else SYSTEM
MSG = [{"role": "user", "content": "hello"}]


def rows(**flt):
    db = database.SessionLocal()
    try:
        q = db.query(LLMUsage)
        for k, v in flt.items():
            q = q.filter(getattr(LLMUsage, k) == v)
        return q.order_by(LLMUsage.id).all()
    finally:
        db.close()


def reset():
    GW.reset_for_tests()
    clients.clear()
    db = database.SessionLocal()
    db.query(LLMUsage).delete()
    db.commit()
    db.close()


print("1) ledger: tokens, cost, latency, attribution")
reset()
tok = GW.CALLER.set({"agent": "emp_1", "cycle": "cyc_9"})
own = LP.LLM_OWNER.set((7, "employee", None))
r = GW.chat(SYSTEM, MSG, client=Fake(["hi"], cost=0.0042))
LP.LLM_OWNER.reset(own)
GW.CALLER.reset(tok)
row = rows()[-1]
check("answer returned", r.text == "hi")
check("tokens recorded", (row.prompt_tokens, row.completion_tokens) == (100, 50))
check("estimated cost from price table", abs(row.estimated_cost_usd - (100 * 1 + 50 * 2) / 1e6) < 1e-9,
      row.estimated_cost_usd)
check("actual cost from provider usage.cost", row.actual_cost_usd == 0.0042)
check("attributed to tenant/agent/cycle", (row.user_id, row.agent_id, row.cycle_id) == (7, "emp_1", "cyc_9"))
check("status ok, latency measured", row.status == "ok" and row.latency_ms >= 0)

print("2) daily budgets (ledger-based, so every process sees the same spend)")
os.environ["LLM_BUDGET_TENANT_DAILY_USD"] = "0.005"
own = LP.LLM_OWNER.set((7, "chat"))
check("a call while still under the budget goes through (it may overshoot by that one call)",
      GW.chat(SYSTEM, MSG, client=Fake(["x"], cost=0.002)).text == "x")
try:
    GW.chat(SYSTEM, MSG, client=Fake(["x2"]))
    check("tenant over its daily USD budget is refused", False)
except GW.LLMBudgetExceeded as e:
    check("tenant over its daily USD budget is refused", "tenant" in e.limit, e.limit)
LP.LLM_OWNER.reset(own)
check("the refusal is logged in the ledger", rows()[-1].status == "budget")
own = LP.LLM_OWNER.set((8, "chat"))
check("another tenant is not affected", GW.chat(SYSTEM, MSG, client=Fake(["y"])).text == "y")
LP.LLM_OWNER.reset(own)
os.environ.pop("LLM_BUDGET_TENANT_DAILY_USD")
os.environ["LLM_BUDGET_AGENT_DAILY_TOKENS"] = "100"
tok = GW.CALLER.set({"agent": "emp_1"})
try:
    GW.chat(SYSTEM, MSG, client=Fake(["z"]))
    check("agent over its daily token budget is refused", False)
except GW.LLMBudgetExceeded as e:
    check("agent over its daily token budget is refused", "agent" in e.limit)
GW.CALLER.reset(tok)
os.environ.pop("LLM_BUDGET_AGENT_DAILY_TOKENS")
os.environ["LLM_BUDGET_GLOBAL_DAILY_USD"] = "0.000001"
try:
    GW.chat(SYSTEM, MSG, client=Fake(["g"]))
    check("global daily budget stops everyone", False)
except GW.LLMBudgetExceeded:
    check("global daily budget stops everyone", True)
os.environ.pop("LLM_BUDGET_GLOBAL_DAILY_USD")
from app.aeos.runtime.budget import BudgetExceeded  # noqa: E402

check("LLMBudgetExceeded is a cycle BudgetExceeded (phases handle it the same way)",
      issubclass(GW.LLMBudgetExceeded, BudgetExceeded))

print("3) RPM limit")
reset()
os.environ.update(LLM_RPM="2", LLM_RATE_WAIT_SECONDS="0.3")
GW.chat(SYSTEM, MSG, client=Fake())
GW.chat(SYSTEM, MSG, client=Fake())
try:
    GW.chat(SYSTEM, MSG, client=Fake())
    check("third call in the minute is rate limited", False)
except GW.LLMRateLimited:
    check("third call in the minute is rate limited", True)
os.environ.pop("LLM_RPM")
GW.reset_for_tests()

print("4) retries: transient yes (backoff), permanent no, non-idempotent no")
reset()
f = Fake([HTTPErr(429, "0.05"), HTTPErr(503), "after"])
t0 = time.monotonic()
r = GW.chat(SYSTEM, MSG, client=f)
check("429 then 503 retried, third attempt answered", r.text == "after" and r.attempts == 3, r.attempts)
check("backoff waited between attempts", time.monotonic() - t0 >= 1.0, round(time.monotonic() - t0, 2))
check("each failed attempt is in the ledger", [x.status for x in rows()] == ["rate_limited", "error", "ok"],
      [x.status for x in rows()])
f = Fake([HTTPErr(400), "never"])
try:
    GW.chat(SYSTEM, MSG, client=f)
    check("400 is not retried", False)
except HTTPErr:
    check("400 is not retried", len(f.calls) == 1, len(f.calls))
f = Fake([HTTPErr(503), "never"])
try:
    GW.chat(SYSTEM, MSG, client=f, idempotent=False)
    check("non-idempotent call is never retried", False)
except HTTPErr:
    check("non-idempotent call is never retried", len(f.calls) == 1)

print("5) fallback model when the primary keeps failing")
reset()
os.environ["LLM_FALLBACK_MODELS"] = "backup/model"
os.environ["LLM_MAX_RETRIES"] = "1"
r = GW.chat(SYSTEM, MSG, client=Fake([HTTPErr(500), HTTPErr(502)]))
check("answered by the fallback model", r.model == "backup/model" and r.text == "ok", (r.model, r.text))
check("ledger marks the fallback", rows()[-1].fallback_from == "sys/model")
try:
    GW.chat(SYSTEM, MSG, client=Fake([HTTPErr(500)] * 5), idempotent=False)
    check("non-idempotent call never falls back", False)
except HTTPErr:
    check("non-idempotent call never falls back", True)
os.environ.pop("LLM_FALLBACK_MODELS")
os.environ["LLM_MAX_RETRIES"] = "0"

print("6) circuit breaker: open → half-open → closed")
reset()
f = Fake([HTTPErr(500)] * 3)
for _ in range(3):
    try:
        GW.chat(SYSTEM, MSG, client=f)
    except HTTPErr:
        pass
check("3 consecutive failures open the breaker", GW._breaker("openrouter", "sys/model").state() == "open")
n = len(f.calls)
try:
    GW.chat(SYSTEM, MSG, client=f)
    check("open breaker fails fast", False)
except GW.LLMUnavailable:
    check("open breaker fails fast without calling the provider", len(f.calls) == n)
time.sleep(1.1)
r = GW.chat(SYSTEM, MSG, client=Fake(["back"]))
check("after the open window one trial call goes through and closes it",
      r.text == "back" and GW._breaker("openrouter", "sys/model").state() == "closed")
os.environ["LLM_MAX_RETRIES"] = "2"

print("7) task routing, output cap, cache")
reset()
os.environ["LLM_ROUTE_CLASSIFY"] = "cheap/model"
r = GW.chat(SYSTEM, MSG, task="classify")
check("system model routed by task type", r.model == "cheap/model", r.model)
user_ep = ep("user/own-model")
r = GW.chat(user_ep, MSG, task="classify", client=Fake())
check("a model the user chose is never re-routed", r.model == "user/own-model", r.model)
os.environ.pop("LLM_ROUTE_CLASSIFY")
os.environ["LLM_MAX_OUTPUT_TOKENS"] = "256"
f = Fake()
GW.chat(SYSTEM, MSG, max_tokens=5000, client=f)
check("max_tokens capped", f.calls[-1]["max_tokens"] == 256, f.calls[-1]["max_tokens"])
check("timeout always set", f.calls[-1]["timeout"] == 60)
os.environ.pop("LLM_MAX_OUTPUT_TOKENS")
f = Fake(["first", "second"])
own = LP.LLM_OWNER.set((7, "chat"))
a = GW.chat(SYSTEM, MSG, temperature=0, cache_ttl=60, client=f)
b = GW.chat(SYSTEM, MSG, temperature=0, cache_ttl=60, client=f)
LP.LLM_OWNER.reset(own)
check("deterministic opt-in call served from cache", b.text == "first" and b.cached and len(f.calls) == 1)
own = LP.LLM_OWNER.set((8, "chat"))
c = GW.chat(SYSTEM, MSG, temperature=0, cache_ttl=60, client=f)
LP.LLM_OWNER.reset(own)
check("cache never crosses tenants", c.text == "second" and not c.cached)
d = GW.chat(SYSTEM, MSG, temperature=0.7, cache_ttl=60, client=Fake(["fresh"]))
check("non-deterministic calls are never cached", d.text == "fresh" and not d.cached)

print("8) provider integration")
reset()
from app.aeos.core.llm import OpenAICompatibleLLMProvider  # noqa: E402

prov = OpenAICompatibleLLMProvider(SYSTEM)
prov._client = Fake(["from provider"])
check("phase LLM calls go through the gateway", prov.complete("s", "p") == "from provider" and rows())
prov._client = Fake([HTTPErr(400)])
check("a provider error stays an empty answer (old contract)", prov.complete("s", "p") == "")
os.environ["LLM_BUDGET_GLOBAL_DAILY_USD"] = "0.0000001"
try:
    prov.complete("s", "p")
    check("a budget stop propagates to the phase", False)
except GW.LLMBudgetExceeded:
    check("a budget stop propagates to the phase", True)
os.environ.pop("LLM_BUDGET_GLOBAL_DAILY_USD")

print("9) FinOps report")
s = GW.stats()
check("by model/agent/tenant/task present", all(k in s for k in ("by_model", "by_agent", "by_tenant", "by_task")))
m = s["by_model"].get("openrouter/sys/model", {})
check("latency p95 and error rate per model", "latency_ms_p95" in m and "error_rate" in m, m)

print("\n" + ("✅ كل الفحوص نجحت" if not FAILED else f"❌ فشل {len(FAILED)}: {FAILED}"))
sys.exit(1 if FAILED else 0)
