"""LLM gateway: the ONE call path to any chat-completions endpoint that ``resolve_llm()`` picked.

``resolve_llm()`` still decides WHICH endpoint/key (system default, the user's own provider, an employee's model).
This module decides HOW the call is made, for every caller:

- Budgets, per UTC day, summed from the ``llm_usage`` ledger so every process enforces the same spend:
  ``LLM_BUDGET_{GLOBAL,TENANT,AGENT}_DAILY_USD`` and ``..._DAILY_TOKENS`` (0 = no limit). The per-cycle budget
  (calls/tokens/cost/deadline) stays in ``app.aeos.runtime.budget`` and is charged by ``RoutedLLMProvider``.
  Exceeding one raises ``LLMBudgetExceeded`` (a ``BudgetExceeded``, so cycle phases treat it the same way).
- Rate limits per process: ``LLM_RPM``/``LLM_TPM`` (global) and ``LLM_TENANT_RPM``. A call waits up to
  ``LLM_RATE_WAIT_SECONDS`` for the window, then raises ``LLMRateLimited``. Concurrency stays the ``llm`` bulkhead.
- Routing by task: ``LLM_ROUTE_<TASK>=<model>`` replaces the SYSTEM default model for that task type (a model the
  user or employee chose is never overridden). ``LLM_FALLBACK_MODELS`` (comma list, system key) are tried when the
  primary is unavailable (circuit open, retries exhausted on 429/5xx/timeouts).
- Circuit breaker per (provider, model): ``LLM_BREAKER_FAILURES`` (5) consecutive failures open it for
  ``LLM_BREAKER_OPEN_SECONDS`` (30); then one trial call (half-open) decides.
- Retries only for transient errors (429, 5xx, timeout, connection), exponential backoff with jitter, honouring
  ``Retry-After``; ``LLM_MAX_RETRIES`` (2). ``idempotent=False`` (a call whose output triggers an external
  effect directly) never retries and never falls back.
- ``LLM_TIMEOUT_SECONDS`` (60) per request and ``LLM_MAX_OUTPUT_TOKENS`` (4096) cap on ``max_tokens``.
- Cache only when the caller asks (``cache_ttl``) and only for deterministic calls (temperature 0). It is keyed by
  user, so one tenant never gets another's answer.
- Every call writes a ledger row: tokens, estimated cost (catalog price or ``LLM_PRICE_IN/OUT_PER_M``), actual cost
  (OpenRouter ``usage.cost``), latency, status (ok/empty/error/…), attempts, fallback, agent, cycle, task.
"""
from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import logging
import os
import random
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Deque, Dict, List, Optional, Tuple

from app.aeos.runtime.budget import BudgetExceeded

logger = logging.getLogger("moj.llm_gateway")

#: who is calling — set by the cycle runner (agent/cycle) and callers (task); merged with LLM_OWNER for the user
CALLER: contextvars.ContextVar = contextvars.ContextVar("llm_caller", default=None)


class LLMError(RuntimeError):
    pass


class LLMBudgetExceeded(BudgetExceeded):
    pass


class LLMRateLimited(LLMError):
    pass


class LLMUnavailable(LLMError):
    pass


def _f(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except ValueError:
        return float(default)


@dataclass
class Result:
    text: str
    raw: Any = None
    model: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    cached: bool = False
    attempts: int = 0
    fallback_from: Optional[str] = None


# ───────────────────────── circuit breaker ─────────────────────────
@dataclass
class _Breaker:
    failures: int = 0
    opened_at: float = 0.0
    trial: bool = False
    opens: int = 0

    def allow(self) -> bool:
        if not self.opened_at:
            return True
        if time.monotonic() - self.opened_at >= _f("LLM_BREAKER_OPEN_SECONDS", 30) and not self.trial:
            self.trial = True                   # half-open: exactly one trial call
            return True
        return False

    def success(self) -> None:
        self.failures, self.opened_at, self.trial = 0, 0.0, False

    def failure(self) -> None:
        self.failures += 1
        if self.trial or self.failures >= int(_f("LLM_BREAKER_FAILURES", 5)):
            if not self.opened_at or self.trial:
                self.opens += 1
            self.opened_at, self.trial = time.monotonic(), False

    def state(self) -> str:
        return "half_open" if self.trial else ("open" if self.opened_at else "closed")


_breakers: Dict[Tuple[str, str], _Breaker] = {}
_lock = threading.Lock()


def _breaker(provider: str, model: str) -> _Breaker:
    with _lock:
        return _breakers.setdefault((provider, model), _Breaker())


# ───────────────────────── rate limits (per process, sliding 60 s) ─────────────────────────
_calls: Deque[Tuple[float, Optional[int], int]] = deque()     # (t, user, tokens)


def _rate_wait(user_id: Optional[int], tokens: int) -> None:
    rpm, tpm, trpm = _f("LLM_RPM", 0), _f("LLM_TPM", 0), _f("LLM_TENANT_RPM", 0)
    if not (rpm or tpm or trpm):
        return
    deadline = time.monotonic() + _f("LLM_RATE_WAIT_SECONDS", 10)
    while True:
        now = time.monotonic()
        with _lock:
            while _calls and now - _calls[0][0] > 60:
                _calls.popleft()
            n = len(_calls)
            tok = sum(c[2] for c in _calls)
            mine = sum(1 for c in _calls if c[1] == user_id) if user_id is not None else 0
            ok = ((not rpm or n < rpm) and (not tpm or tok + tokens <= tpm)
                  and (not trpm or user_id is None or mine < trpm))
            if ok:
                _calls.append((now, user_id, tokens))
                return
            wait = 60 - (now - _calls[0][0]) if _calls else 0.5
        if now >= deadline:
            raise LLMRateLimited(f"LLM rate limit (rpm={rpm or '-'} tpm={tpm or '-'} tenant_rpm={trpm or '-'})")
        time.sleep(min(max(wait, 0.05), deadline - now, 1.0))


# ───────────────────────── cache (opt-in, per user) ─────────────────────────
_cache: Dict[str, Tuple[float, Result]] = {}


def _cache_key(user_id, model, messages, max_tokens, extra) -> str:
    raw = json.dumps([user_id, model, messages, max_tokens, extra], sort_keys=True, ensure_ascii=False,
                     default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ───────────────────────── prices and budgets ─────────────────────────
def _price(model: str) -> Tuple[float, float]:
    """USD per million tokens (prompt, completion): the OpenRouter catalog if already loaded, else env defaults."""
    try:
        from app.core import llm_catalog

        for m in llm_catalog._OR_CACHE.get("items") or []:
            if m.get("id") == model and m.get("price_in") is not None:
                return float(m["price_in"] or 0), float(m.get("price_out") or 0)
    except Exception:  # noqa: BLE001
        pass
    return _f("LLM_PRICE_IN_PER_M", 1.0), _f("LLM_PRICE_OUT_PER_M", 3.0)


def estimate_cost(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    p_in, p_out = _price(model)
    return round((prompt_tokens * p_in + completion_tokens * p_out) / 1_000_000, 6)


_spend_cache: Dict[Tuple[str, Any], Tuple[float, Tuple[float, int]]] = {}


def _spent_today(scope: str, value: Any) -> Tuple[float, int]:
    """(USD, tokens) spent since 00:00 UTC for global/tenant/agent — cached 5 s per process."""
    key = (scope, value)
    hit = _spend_cache.get(key)
    if hit and time.monotonic() - hit[0] < _f("LLM_BUDGET_CACHE_SECONDS", 5):
        return hit[1]
    from sqlalchemy import func

    from app.db import database
    from app.db.models import LLMUsage

    since = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    db = database.SessionLocal()
    try:
        cost = func.coalesce(LLMUsage.actual_cost_usd, LLMUsage.estimated_cost_usd)
        q = db.query(func.coalesce(func.sum(cost), 0.0),
                     func.coalesce(func.sum(LLMUsage.prompt_tokens + LLMUsage.completion_tokens), 0)
                     ).filter(LLMUsage.created_at >= since, LLMUsage.cached.is_(False))
        if scope == "tenant":
            q = q.filter(LLMUsage.user_id == value)
        elif scope == "agent":
            q = q.filter(LLMUsage.agent_id == value)
        usd, tokens = q.one()
    finally:
        db.close()
    out = (float(usd or 0), int(tokens or 0))
    _spend_cache[key] = (time.monotonic(), out)
    return out


def _check_budgets(user_id: Optional[int], agent: Optional[str]) -> None:
    for scope, value in (("global", None), ("tenant", user_id), ("agent", agent)):
        if scope != "global" and value is None:
            continue
        usd_cap = _f(f"LLM_BUDGET_{scope.upper()}_DAILY_USD", 0)
        tok_cap = _f(f"LLM_BUDGET_{scope.upper()}_DAILY_TOKENS", 0)
        if not (usd_cap or tok_cap):
            continue
        usd, tokens = _spent_today(scope, value)
        if usd_cap and usd >= usd_cap:
            raise LLMBudgetExceeded(f"llm_{scope}_daily_usd", f"{usd:.4f} ≥ {usd_cap} USD today")
        if tok_cap and tokens >= tok_cap:
            raise LLMBudgetExceeded(f"llm_{scope}_daily_tokens", f"{tokens} ≥ {int(tok_cap)} tokens today")


# ───────────────────────── ledger ─────────────────────────
def _record(**row) -> None:
    if row.get("status") in ("ok", "empty", "error", "rate_limited"):
        try:
            from app.core import observability as OBS

            OBS.LLM.labels(row.get("model") or "?", row["status"]).observe((row.get("latency_ms") or 0) / 1000)
        except Exception:  # noqa: BLE001
            pass
    try:
        from app.db import database
        from app.db.models import LLMUsage

        db = database.SessionLocal()
        try:
            db.add(LLMUsage(created_at=datetime.utcnow(), **row))
            db.commit()
        finally:
            db.close()
        for key in [k for k in _spend_cache]:
            _spend_cache.pop(key, None)
    except Exception:  # noqa: BLE001 - accounting must never fail the call
        logger.warning("llm usage ledger write failed", exc_info=True)


# ───────────────────────── errors ─────────────────────────
def _status_of(exc: Exception) -> Optional[int]:
    for attr in ("status_code", "status"):
        v = getattr(exc, attr, None)
        if isinstance(v, int):
            return v
    resp = getattr(exc, "response", None)
    return getattr(resp, "status_code", None)


#: نفاد رصيد المزوّد (HTTP 402): يُعلَّم لكل العمليات 10 دقائق، ويُمسح عند أول نداء ناجح. قيس 2026-12-16: كل
#: الموظفين «لم يجدوا محتوى» في كل دورة لأن الرصيد نفد — المزوّد يعيد نصاً فارغاً والحارس المغلق يرفض كل شيء
CREDITS_TTL = 600
_credits = {"at": 0.0}


def _mark_credits(exhausted: bool) -> None:
    if not exhausted and not _credits["at"]:
        return
    _credits["at"] = time.time() if exhausted else 0.0
    try:
        from app.services import shared_state as SS

        SS.put("llm_status", "credits_exhausted", time.time() if exhausted else 0, ttl=CREDITS_TTL)
    except Exception:  # noqa: BLE001 - العلامة تحسين للتشخيص
        pass


def credits_exhausted() -> bool:
    """هل نفد رصيد مزوّد النموذج مؤخراً (402)؟ مشتركة بين العمليات."""
    if _credits["at"] and time.time() - _credits["at"] < CREDITS_TTL:
        return True
    try:
        from app.services import shared_state as SS

        at = float(SS.get("llm_status", "credits_exhausted") or 0)
        return bool(at) and time.time() - at < CREDITS_TTL
    except Exception:  # noqa: BLE001
        return False


def _retryable(exc: Exception) -> bool:
    code = _status_of(exc)
    if code is not None:
        return code == 429 or code >= 500 or code == 408
    name = type(exc).__name__.lower()
    return any(k in name for k in ("timeout", "connection", "apiconnection", "ratelimit"))


def _retry_after(exc: Exception) -> Optional[float]:
    resp = getattr(exc, "response", None)
    try:
        raw = resp.headers.get("retry-after") if resp is not None else None
        return min(float(raw), 20.0) if raw else None
    except Exception:  # noqa: BLE001
        return None


# ───────────────────────── the call ─────────────────────────
def _who(user_id: Optional[int]) -> Tuple[Optional[int], Optional[str], Optional[str], Optional[str]]:
    from app.core.llm_provider import LLM_OWNER

    caller = CALLER.get() or {}
    owner = LLM_OWNER.get()
    uid = user_id if user_id is not None else (owner[0] if owner else None)
    try:
        uid = int(uid) if uid is not None else None
    except (TypeError, ValueError):
        uid = None
    return uid, caller.get("agent"), caller.get("cycle"), caller.get("task")


def _route(endpoint, task: str):
    """Task routing applies to the system default model only — never to a model the user/employee chose."""
    from app.core import feature_flags

    route = (os.getenv(f"LLM_ROUTE_{task.upper()}") or "").strip() if feature_flags.enabled("llm_task_routing") else ""
    if not route or route == endpoint.model:
        return endpoint
    from app.core.llm_provider import resolve_llm

    system = resolve_llm()
    if endpoint.model != system.model or endpoint.provider != system.provider:
        return endpoint
    return resolve_llm(model=route)


def _client_for(endpoint, cache: Dict[tuple, Any] = {}):  # noqa: B006 - per-process client cache
    from openai import OpenAI

    key = endpoint.cache_key
    if key not in cache:
        cache[key] = OpenAI(**endpoint.client_kwargs(), max_retries=0)
    return cache[key]


def _approx_tokens(messages: List[Dict[str, Any]]) -> int:
    return sum(len(str(m.get("content") or "")) for m in messages) // 3 + 1


def chat(endpoint, messages: List[Dict[str, Any]], *, task: str = "general", max_tokens: Optional[int] = None,
         temperature: Optional[float] = None, idempotent: bool = True, timeout: Optional[float] = None,
         cache_ttl: float = 0.0, user_id: Optional[int] = None, extra: Optional[Dict[str, Any]] = None,
         client: Any = None) -> Result:
    """One chat completion through budgets, rate limits, breaker, retries, fallback and the usage ledger."""
    from app.core import observability as OBS

    with OBS.span("llm.chat", task=task, model=getattr(endpoint, "model", "?")):
        return _chat(endpoint, messages, task=task, max_tokens=max_tokens, temperature=temperature,
                     idempotent=idempotent, timeout=timeout, cache_ttl=cache_ttl, user_id=user_id, extra=extra,
                     client=client)


def _chat(endpoint, messages, *, task, max_tokens, temperature, idempotent, timeout, cache_ttl, user_id, extra,
          client) -> Result:
    uid, agent, cycle, ctx_task = _who(user_id)
    task = (task if task != "general" else (ctx_task or task))[:40]
    endpoint = _route(endpoint, task)
    cap = int(_f("LLM_MAX_OUTPUT_TOKENS", 4096))
    max_tokens = min(int(max_tokens or endpoint.max_tokens or cap), cap)
    temperature = endpoint.temperature if temperature is None else temperature
    timeout = timeout or _f("LLM_TIMEOUT_SECONDS", 60)
    extra = dict(extra or {})

    key = None
    if cache_ttl and float(temperature or 0) == 0.0:
        key = _cache_key(uid, endpoint.model, messages, max_tokens, extra)
        hit = _cache.get(key)
        if hit and hit[0] > time.monotonic():
            res = hit[1]
            _record(provider=endpoint.provider, model=endpoint.model, task=task, user_id=uid, agent_id=agent,
                    cycle_id=cycle, prompt_tokens=0, completion_tokens=0, estimated_cost_usd=0.0,
                    actual_cost_usd=0.0, latency_ms=0, status="cached", attempts=0, fallback_from=None,
                    cached=True, output_chars=len(res.text), error=None)
            return Result(**{**res.__dict__, "cached": True})

    try:
        _check_budgets(uid, agent)
    except LLMBudgetExceeded as e:
        _record(provider=endpoint.provider, model=endpoint.model, task=task, user_id=uid, agent_id=agent,
                cycle_id=cycle, prompt_tokens=0, completion_tokens=0, estimated_cost_usd=0.0, actual_cost_usd=None,
                latency_ms=0, status="budget", attempts=0, fallback_from=None, cached=False, output_chars=0,
                error=str(e)[:300])
        raise
    _rate_wait(uid, _approx_tokens(messages) + max_tokens)

    candidates = [endpoint]
    from app.core import feature_flags

    if idempotent and feature_flags.enabled("llm_fallback_models"):
        from app.core.llm_provider import resolve_llm

        for model in [m.strip() for m in (os.getenv("LLM_FALLBACK_MODELS") or "").split(",") if m.strip()]:
            if model != endpoint.model:
                with contextlib.suppress(Exception):
                    fb = resolve_llm(model=model)
                    if fb.available:
                        candidates.append(fb)

    last_exc: Optional[Exception] = None
    attempts = 0
    for i, ep in enumerate(candidates):
        br = _breaker(ep.provider, ep.model)
        if not br.allow():
            last_exc = LLMUnavailable(f"circuit open for {ep.provider}/{ep.model}")
            continue
        tries = 1 + (int(_f("LLM_MAX_RETRIES", 2)) if idempotent else 0)
        for n in range(tries):
            attempts += 1
            body = dict(extra)
            if ep.is_openrouter:
                body.setdefault("extra_body", {}).setdefault("usage", {"include": True})
            started = time.monotonic()
            try:
                cli = client if (client is not None and i == 0) else _client_for(ep)
                resp = cli.chat.completions.create(model=ep.model, messages=messages, max_tokens=max_tokens,
                                                   temperature=temperature, timeout=timeout, **body)
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                br.failure()
                transient = _retryable(exc)
                if _status_of(exc) == 402:
                    _mark_credits(True)
                _record(provider=ep.provider, model=ep.model, task=task, user_id=uid, agent_id=agent, cycle_id=cycle,
                        prompt_tokens=0, completion_tokens=0, estimated_cost_usd=0.0, actual_cost_usd=None,
                        latency_ms=int((time.monotonic() - started) * 1000),
                        status="rate_limited" if _status_of(exc) == 429 else "error", attempts=attempts,
                        fallback_from=endpoint.model if i else None, cached=False, output_chars=0,
                        error=f"{type(exc).__name__}: {str(exc)[:240]}")
                if not transient or not idempotent:
                    raise
                if n + 1 < tries and br.allow():
                    delay = _retry_after(exc) or min(1.0 * (2 ** n), 8.0)
                    time.sleep(delay + random.uniform(0, delay / 2))
                    continue
                break
            br.success()
            _mark_credits(False)
            usage = getattr(resp, "usage", None)
            pt = int(getattr(usage, "prompt_tokens", 0) or 0)
            ct = int(getattr(usage, "completion_tokens", 0) or 0)
            actual = getattr(usage, "cost", None)
            if actual is None and isinstance(getattr(usage, "model_extra", None), dict):
                actual = usage.model_extra.get("cost")
            text = ""
            try:
                text = resp.choices[0].message.content or ""
            except Exception:  # noqa: BLE001
                pass
            has_tools = bool(getattr(getattr(resp.choices[0], "message", None), "tool_calls", None)) \
                if getattr(resp, "choices", None) else False
            est = estimate_cost(ep.model, pt, ct)
            _record(provider=ep.provider, model=ep.model, task=task, user_id=uid, agent_id=agent, cycle_id=cycle,
                    prompt_tokens=pt, completion_tokens=ct, estimated_cost_usd=est,
                    actual_cost_usd=float(actual) if actual is not None else None,
                    latency_ms=int((time.monotonic() - started) * 1000),
                    status="ok" if (text.strip() or has_tools) else "empty", attempts=attempts,
                    fallback_from=endpoint.model if i else None, cached=False, output_chars=len(text), error=None)
            res = Result(text=text, raw=resp, model=ep.model, prompt_tokens=pt, completion_tokens=ct,
                         cost_usd=float(actual) if actual is not None else est, attempts=attempts,
                         fallback_from=endpoint.model if i else None)
            if key:
                _cache[key] = (time.monotonic() + cache_ttl, res)
            return res
    if isinstance(last_exc, LLMUnavailable) or last_exc is None:
        raise last_exc or LLMUnavailable("no LLM endpoint available")
    raise last_exc


# ───────────────────────── reporting ─────────────────────────
def stats(hours: float = 24.0) -> Dict[str, Any]:
    """Spend and health over the last ``hours``: by model, agent and tenant; p50/p95 latency; error/empty rates;
    breakers; today's spend against each configured budget."""
    from app.db import database
    from app.db.models import LLMUsage

    since = datetime.utcnow() - timedelta(hours=hours)
    db = database.SessionLocal()
    try:
        rows = (db.query(LLMUsage.provider, LLMUsage.model, LLMUsage.agent_id, LLMUsage.user_id, LLMUsage.status,
                         LLMUsage.prompt_tokens, LLMUsage.completion_tokens, LLMUsage.estimated_cost_usd,
                         LLMUsage.actual_cost_usd, LLMUsage.latency_ms, LLMUsage.task)
                .filter(LLMUsage.created_at >= since).order_by(LLMUsage.id.desc()).limit(50000).all())
    finally:
        db.close()

    def group(idx):
        out: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            k = str(r[idx]) if idx != 1 else f"{r[0]}/{r[1]}"
            g = out.setdefault(k, {"calls": 0, "tokens": 0, "estimated_usd": 0.0, "actual_usd": 0.0,
                                   "errors": 0, "empty": 0, "_lat": []})
            g["calls"] += 1
            g["tokens"] += r[5] + r[6]
            g["estimated_usd"] += r[7] or 0
            g["actual_usd"] += r[8] or 0
            g["errors"] += int(r[4] in ("error", "rate_limited"))
            g["empty"] += int(r[4] == "empty")
            if r[4] == "ok":
                g["_lat"].append(r[9])
        for g in out.values():
            lat = sorted(g.pop("_lat"))
            g["latency_ms_p50"] = lat[len(lat) // 2] if lat else None
            g["latency_ms_p95"] = lat[min(len(lat) - 1, int(.95 * len(lat)))] if lat else None
            g["error_rate"] = round(g["errors"] / g["calls"], 4)
            g["empty_rate"] = round(g["empty"] / g["calls"], 4)
            g["estimated_usd"] = round(g["estimated_usd"], 6)
            g["actual_usd"] = round(g["actual_usd"], 6)
        return out

    budgets = {}
    for scope in ("global", "tenant", "agent"):
        usd_cap = _f(f"LLM_BUDGET_{scope.upper()}_DAILY_USD", 0)
        tok_cap = _f(f"LLM_BUDGET_{scope.upper()}_DAILY_TOKENS", 0)
        if usd_cap or tok_cap:
            budgets[scope] = {"daily_usd": usd_cap or None, "daily_tokens": int(tok_cap) or None}
    if "global" in budgets:
        usd, tok = _spent_today("global", None)
        budgets["global"].update(spent_usd=round(usd, 6), spent_tokens=tok)
    with _lock:
        breakers = {f"{p}/{m}": {"state": b.state(), "failures": b.failures, "opens": b.opens}
                    for (p, m), b in _breakers.items()}
    return {"window_hours": hours, "calls": len(rows), "by_model": group(1), "by_agent": group(2),
            "by_tenant": group(3), "by_task": group(10), "budgets": budgets, "breakers": breakers,
            "limits": {"rpm": _f("LLM_RPM", 0) or None, "tpm": _f("LLM_TPM", 0) or None,
                       "tenant_rpm": _f("LLM_TENANT_RPM", 0) or None,
                       "max_output_tokens": int(_f("LLM_MAX_OUTPUT_TOKENS", 4096)),
                       "timeout_s": _f("LLM_TIMEOUT_SECONDS", 60)}}


def reset_for_tests() -> None:
    with _lock:
        _breakers.clear()
        _calls.clear()
    _cache.clear()
    _spend_cache.clear()
