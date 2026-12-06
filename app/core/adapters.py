"""Adapter contracts for every external integration: X (X Suite), Telegram, MCP servers, outbound webhooks.

Each adapter declares a versioned ``AdapterSpec``: typed operations with an input and output schema, the effect
(``read`` | ``external_write``), whether retrying is safe, the approval policy, a timeout and a rate limit, plus
capabilities and a health check. ``invoke()`` (sync callers) and ``track()`` (async callers / thin wrappers) apply,
for every adapter the same way:

- capability negotiation: unknown operation or ``min_version`` above the adapter's version → ``AdapterUnsupported``
- input validation against the schema → ``AdapterInputError`` (nothing is sent)
- approval policy: ``explicit`` ops need ``approved=True`` from the caller; ``security_gateway`` ops are gated by
  ``app.aeos.security`` (default-deny) before they reach the adapter; ``owner_configured`` = the owner set up this
  integration and its recipient (Telegram reply to the linked chat)
- per-adapter rate limit (per process, 60 s window) and circuit breaker (``ADAPTER_BREAKER_FAILURES`` 5,
  ``ADAPTER_BREAKER_OPEN_SECONDS`` 30)
- retries with backoff ONLY for ``idempotent`` operations (reads); an external write is never retried blindly
- idempotency receipts for external writes given an ``idempotency_key`` (PostgreSQL ``shared_state``): SUCCEEDED
  returns the stored result without calling again; IN_PROGRESS/UNKNOWN refuses (fail-closed, verify first);
  FAILED (definitely not applied) may run again. ``partial`` results are kept as PARTIAL.
- output validation: a response that no longer matches the contract is a ``contract_violation`` (dead-lettered)
- dead-letter queue (``adapter_dlq`` in ``shared_state``, 14 days) for failures, with secrets redacted
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import random
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, List, Optional

logger = logging.getLogger("moj.adapters")

_SECRET_KEYS = ("token", "password", "secret", "cookie", "authorization", "api_key", "key")


class AdapterError(RuntimeError):
    pass


class AdapterUnsupported(AdapterError):
    pass


class AdapterInputError(AdapterError):
    pass


class AdapterContractError(AdapterError):
    """The external service answered in a shape the contract does not allow (its API changed)."""


class AdapterRejected(AdapterError):
    """The service definitely refused (4xx, validation): nothing was applied, so a later run is safe."""


class AdapterUnavailable(AdapterError):
    pass


class AdapterApprovalRequired(AdapterError):
    pass


class AdapterDuplicate(AdapterError):
    """Same idempotency key is in progress or its outcome is unknown — verify before repeating."""


@dataclass
class Operation:
    input: Dict[str, Any]
    output: Dict[str, Any]
    effect: str = "read"                    # read | external_write
    idempotent: bool = True
    approval: str = "none"                  # none | explicit | security_gateway | owner_configured
    timeout_s: float = 30.0
    rate_per_min: int = 0


@dataclass
class AdapterSpec:
    name: str
    version: str
    operations: Dict[str, Operation]
    capabilities: List[str] = field(default_factory=list)
    health: Optional[Callable[[], bool]] = None
    terms: str = ""                          # provider policy the operations must respect


# ───────────────────────── schema validation (JSON-schema subset) ─────────────────────────
_TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "object": dict, "array": list}


def validate(value: Any, schema: Dict[str, Any], path: str = "$") -> List[str]:
    errors: List[str] = []
    t = schema.get("type")
    if t:
        types = t if isinstance(t, list) else [t]
        ok = any((value is None if x == "null" else isinstance(value, _TYPES[x])
                  and not (x in ("integer", "number") and isinstance(value, bool))) for x in types)
        if not ok:
            return [f"{path}: expected {t}, got {type(value).__name__}"]
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: not one of {schema['enum']}")
    if isinstance(value, str):
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append(f"{path}: longer than {schema['maxLength']}")
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(f"{path}: shorter than {schema['minLength']}")
        if "pattern" in schema:
            import re
            if not re.fullmatch(schema["pattern"], value):
                errors.append(f"{path}: does not match {schema['pattern']}")
    if isinstance(value, list):
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path}: more than {schema['maxItems']} items")
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{path}: fewer than {schema['minItems']} items")
        for i, item in enumerate(value):
            if "items" in schema:
                errors += validate(item, schema["items"], f"{path}[{i}]")
    if isinstance(value, dict):
        for k in schema.get("required", []):
            if k not in value:
                errors.append(f"{path}.{k}: required")
        props = schema.get("properties", {})
        for k, v in value.items():
            if k in props:
                errors += validate(v, props[k], f"{path}.{k}")
            elif schema.get("additionalProperties") is False:
                errors.append(f"{path}.{k}: not allowed")
    return errors


def _redact(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: ("***" if any(s in str(k).lower() for s in _SECRET_KEYS) else _redact(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_redact(v) for v in obj]
    if isinstance(obj, str) and len(obj) > 500:
        return obj[:500] + "…"
    return obj


# ───────────────────────── breaker + rate ─────────────────────────
class _Guard:
    def __init__(self) -> None:
        self.failures = 0
        self.opened_at = 0.0
        self.trial = False
        self.calls: Deque[float] = deque()
        self.counters: Dict[str, int] = {"ok": 0, "failed": 0, "rejected": 0, "contract_violation": 0,
                                         "rate_limited": 0, "breaker_open": 0, "deduplicated": 0, "retried": 0}
        self.lock = threading.Lock()

    def allow(self) -> bool:
        with self.lock:
            if not self.opened_at:
                return True
            if time.monotonic() - self.opened_at >= _f("ADAPTER_BREAKER_OPEN_SECONDS", 30) and not self.trial:
                self.trial = True
                return True
            return False

    def result(self, ok: bool) -> None:
        with self.lock:
            if ok:
                self.failures, self.opened_at, self.trial = 0, 0.0, False
                return
            self.failures += 1
            if self.trial or self.failures >= int(_f("ADAPTER_BREAKER_FAILURES", 5)):
                self.opened_at, self.trial = time.monotonic(), False

    def take(self, per_min: int) -> bool:
        if not per_min:
            return True
        now = time.monotonic()
        with self.lock:
            while self.calls and now - self.calls[0] > 60:
                self.calls.popleft()
            if len(self.calls) >= per_min:
                return False
            self.calls.append(now)
            return True

    def state(self) -> str:
        return "half_open" if self.trial else ("open" if self.opened_at else "closed")


def _f(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except ValueError:
        return float(default)


# ───────────────────────── registry ─────────────────────────
_specs: Dict[str, AdapterSpec] = {}
_guards: Dict[str, _Guard] = {}
_impls: Dict[tuple, Callable[..., Any]] = {}
_rlock = threading.Lock()


def register(spec: AdapterSpec) -> None:
    with _rlock:
        _specs[spec.name] = spec
        _guards.setdefault(spec.name, _Guard())


def implement(adapter: str, op: str, fn: Callable[..., Any]) -> None:
    _impls[(adapter, op)] = fn


def spec(name: str) -> AdapterSpec:
    try:
        return _specs[name]
    except KeyError:
        raise AdapterUnsupported(f"no adapter '{name}'") from None


def _ver(v: str) -> tuple:
    return tuple(int(x) for x in str(v).split(".") if x.isdigit())


def negotiate(name: str, op: str, min_version: Optional[str] = None) -> Operation:
    s = spec(name)
    if op not in s.operations:
        raise AdapterUnsupported(f"{name} v{s.version} has no operation '{op}' (has: {sorted(s.operations)})")
    if min_version and _ver(s.version) < _ver(min_version):
        raise AdapterUnsupported(f"{name} is v{s.version}, caller needs ≥ {min_version}")
    return s.operations[op]


def dead_letter(adapter: str, op: str, params: Any, error: str, kind: str = "failed") -> None:
    try:
        from app.services import shared_state as SS

        SS.put("adapter_dlq", f"{int(time.time())}-{uuid.uuid4().hex[:8]}",
               {"adapter": adapter, "op": op, "kind": kind, "error": str(error)[:400], "params": _redact(params),
                "at": time.time()}, ttl=14 * 86400)
    except Exception:  # noqa: BLE001
        logger.warning("adapter dead-letter write failed", exc_info=True)


def _receipt_key(adapter: str, op: str, key: str) -> str:
    return hashlib.sha256(f"{adapter}|{op}|{key}".encode()).hexdigest()[:48]


def _check_output(name: str, op_name: str, op: Operation, params: Any, out: Any) -> None:
    problems = validate(out, op.output)
    if problems:
        _guards[name].counters["contract_violation"] += 1
        dead_letter(name, op_name, params, "; ".join(problems[:5]), kind="contract_violation")
        raise AdapterContractError(f"{name}.{op_name} response broke the contract: {problems[:3]}")


def invoke(name: str, op_name: str, params: Dict[str, Any], *, secrets: Optional[Dict[str, Any]] = None,
           idempotency_key: Optional[str] = None, approved: bool = False, min_version: Optional[str] = None,
           impl: Optional[Callable[..., Any]] = None) -> Any:
    """Call ``op_name`` on adapter ``name`` under its contract. ``secrets`` reach the implementation only."""
    from app.core import observability as OBS

    with OBS.span(f"adapter.{name}.{op_name}", adapter=name, op=op_name):
        return _invoke(name, op_name, params, secrets=secrets, idempotency_key=idempotency_key, approved=approved,
                       min_version=min_version, impl=impl)


def _invoke(name, op_name, params, *, secrets, idempotency_key, approved, min_version, impl) -> Any:
    op = negotiate(name, op_name, min_version)
    guard = _guards[name]
    problems = validate(params, op.input)
    if problems:
        raise AdapterInputError(f"{name}.{op_name}: " + "; ".join(problems[:5]))
    if op.approval == "explicit" and not approved:
        raise AdapterApprovalRequired(f"{name}.{op_name} has an external effect and needs explicit approval")
    fn = impl or _impls.get((name, op_name))
    if fn is None:
        raise AdapterUnsupported(f"{name}.{op_name} has no implementation in this process")

    rkey = None
    if op.effect == "external_write" and idempotency_key:
        from app.services import shared_state as SS

        rkey = _receipt_key(name, op_name, idempotency_key)
        prior = SS.get("adapter_receipt", rkey)
        if prior and prior.get("status") in ("SUCCEEDED", "PARTIAL"):
            guard.counters["deduplicated"] += 1
            return prior.get("result")
        if prior and prior.get("status") in ("IN_PROGRESS", "UNKNOWN"):
            guard.counters["deduplicated"] += 1
            raise AdapterDuplicate(f"{name}.{op_name} with this key is {prior['status']} — verify before repeating")
        receipt = {"status": "IN_PROGRESS", "adapter": name, "op": op_name, "version": spec(name).version,
                   "started": time.time(), "attempts": int((prior or {}).get("attempts") or 0) + 1}
        if prior is None:
            if not SS.add_once("adapter_receipt", rkey, ttl=7 * 86400, value=receipt):
                raise AdapterDuplicate(f"{name}.{op_name}: a concurrent call holds this key")
        else:
            SS.put("adapter_receipt", rkey, receipt, ttl=7 * 86400)

    def finish(status: str, result: Any = None, error: str = "") -> None:
        if rkey:
            from app.services import shared_state as SS

            SS.put("adapter_receipt", rkey, {"status": status, "adapter": name, "op": op_name,
                                             "version": spec(name).version, "finished": time.time(),
                                             "result": result, "error": error[:300]}, ttl=7 * 86400)

    if not guard.allow():
        guard.counters["breaker_open"] += 1
        finish("FAILED", error="breaker open")
        raise AdapterUnavailable(f"{name} circuit open — calls paused after repeated failures")
    if not guard.take(op.rate_per_min):
        guard.counters["rate_limited"] += 1
        finish("FAILED", error="rate limited")
        raise AdapterUnavailable(f"{name}.{op_name} rate limit ({op.rate_per_min}/min)")

    tries = 1 + (int(_f("ADAPTER_MAX_RETRIES", 2)) if op.idempotent else 0)
    for n in range(tries):
        try:
            out = fn(**params, **(secrets or {}), _timeout=op.timeout_s)
        except AdapterRejected as exc:
            guard.counters["rejected"] += 1
            guard.result(True)                         # the service answered: it is up
            finish("FAILED", error=str(exc))
            dead_letter(name, op_name, params, str(exc), kind="rejected")
            raise
        except Exception as exc:  # noqa: BLE001
            guard.result(False)
            if n + 1 < tries:
                guard.counters["retried"] += 1
                time.sleep(min(0.5 * 2 ** n, 4.0) * (1 + random.random() / 2))
                continue
            guard.counters["failed"] += 1
            # an external write that raised may or may not have landed: UNKNOWN, never auto-repeated
            finish("UNKNOWN" if op.effect == "external_write" else "FAILED", error=f"{type(exc).__name__}: {exc}")
            dead_letter(name, op_name, params, f"{type(exc).__name__}: {exc}")
            raise
        guard.result(True)
        try:
            _check_output(name, op_name, op, params, out)
        except AdapterContractError as exc:
            finish("UNKNOWN" if op.effect == "external_write" else "FAILED", error=str(exc))
            raise
        guard.counters["ok"] += 1
        finish("PARTIAL" if isinstance(out, dict) and out.get("partial") else "SUCCEEDED", result=out)
        return out
    raise AdapterUnavailable(f"{name}.{op_name}: no attempt ran")  # pragma: no cover


@contextlib.contextmanager
def track(name: str, op_name: str, params: Optional[Dict[str, Any]] = None, guard_key: Optional[str] = None):
    """Breaker + counters + dead-letter around a call made elsewhere (async code, existing clients).
    ``guard_key`` gives a sub-target its own breaker (one per MCP server). Raises ``AdapterUnavailable`` before
    the call when the breaker is open."""
    negotiate(name, op_name)
    with _rlock:
        guard = _guards.setdefault(guard_key or name, _Guard())
    from app.core import observability as OBS

    with OBS.span(f"adapter.{name}.{op_name}", adapter=name, op=op_name, target=guard_key or name):
        yield from _tracked(guard, name, op_name, params, guard_key)


def _tracked(guard, name, op_name, params, guard_key):
    if not guard.allow():
        guard.counters["breaker_open"] += 1
        raise AdapterUnavailable(f"{guard_key or name} circuit open — calls paused after repeated failures")
    try:
        yield
    except AdapterRejected as exc:
        guard.counters["rejected"] += 1
        guard.result(True)
        dead_letter(name, op_name, params or {}, str(exc), kind="rejected")
        raise
    except Exception as exc:
        guard.counters["failed"] += 1
        guard.result(False)
        dead_letter(name, op_name, params or {}, f"{type(exc).__name__}: {exc}")
        raise
    guard.counters["ok"] += 1
    guard.result(True)


def contract(name: str, op_name: str):
    """Decorator for an existing function whose keyword arguments ARE the operation's input: validates input,
    breaker/rate, and the output shape (results with ``success: False`` are dead-lettered, not breaker failures)."""
    import functools
    import inspect

    def wrap(fn):
        sig = inspect.signature(fn)

        @functools.wraps(fn)
        def inner(*args, **kwargs):
            bound = sig.bind(*args, **kwargs)
            bound.apply_defaults()
            params = {k: v for k, v in bound.arguments.items() if k in spec(name).operations[op_name].input.get(
                "properties", {})}
            op = negotiate(name, op_name)
            problems = validate(params, op.input)
            if problems:
                dead_letter(name, op_name, params, "; ".join(problems[:5]), kind="input")
                return {"success": False, "message": f"مدخلات {name}.{op_name} خارج العقد: {problems[0]}"}
            guard = _guards[name]
            if not guard.take(op.rate_per_min):
                guard.counters["rate_limited"] += 1
                return {"success": False, "message": f"تجاوز حد {name}.{op_name} ({op.rate_per_min}/دقيقة) — أعد لاحقاً"}
            with track(name, op_name, params):
                out = fn(*args, **kwargs)
            _check_output(name, op_name, op, params, out)
            if isinstance(out, dict) and out.get("success") is False:
                dead_letter(name, op_name, params, str(out.get("message") or out.get("error") or "")[:300],
                            kind="unsuccessful")
            return out
        return inner
    return wrap


def health() -> Dict[str, Any]:
    out = {}
    for name, s in _specs.items():
        g = _guards[name]
        up = None
        if s.health is not None:
            try:
                up = bool(s.health())
            except Exception:  # noqa: BLE001
                up = False
        out[name] = {"version": s.version, "healthy": up, "breaker": g.state(), "capabilities": s.capabilities,
                     "operations": {k: {"effect": v.effect, "idempotent": v.idempotent, "approval": v.approval,
                                        "timeout_s": v.timeout_s, "rate_per_min": v.rate_per_min}
                                    for k, v in s.operations.items()},
                     "counters": dict(g.counters), "terms": s.terms}
    for key, g in _guards.items():
        if ":" in key:
            out.setdefault(key.split(":", 1)[0], {}).setdefault("targets", {})[key.split(":", 1)[1]] = {
                "breaker": g.state(), "counters": dict(g.counters)}
    return out


def dead_letters(limit: int = 50) -> List[Dict[str, Any]]:
    from app.services import shared_state as SS

    items = sorted(SS.items("adapter_dlq"), key=lambda kv: kv[0], reverse=True)[:limit]
    return [{"id": k, **v} for k, v in items]


def reset_for_tests() -> None:
    for g in _guards.values():
        g.__init__()


# ───────────────────────── the platform's contracts ─────────────────────────
_STR = {"type": "string"}
_RESULT = {"type": "object", "required": ["success"], "properties": {"success": {"type": "boolean"}}}
_LABEL = {"type": "string", "minLength": 1, "maxLength": 120}
_URL = {"type": "string", "maxLength": 500,
        "pattern": r"(https?://)?((www|mobile)\.)?(x|twitter)\.com/.+|\d{1,25}"}
_PROFILE = {"type": "string", "maxLength": 500,
            "pattern": r"(https?://)?((www|mobile)\.)?(x|twitter)\.com/.+|@?[A-Za-z0-9_]{1,15}"}


def _xsuite_up() -> bool:
    from app.services import x_bridge

    return bool(x_bridge._is_running())


def _x_write(**props) -> Operation:
    return Operation(input={"type": "object", "required": ["cookie_label", *props.pop("_req", [])],
                            "properties": {"cookie_label": _LABEL, "headless": {"type": "boolean"}, **props}},
                     output=_RESULT, effect="external_write", idempotent=False, approval="security_gateway",
                     timeout_s=300, rate_per_min=int(_f("ADAPTER_X_WRITES_PER_MIN", 30)))


register(AdapterSpec(
    name="x", version="1.0", health=_xsuite_up,
    capabilities=["post", "thread", "quote", "reply", "like", "repost", "follow", "unfollow", "bookmark",
                  "delete", "profile"],
    terms="X automation rules: no spam/bulk duplicate posting, no artificial engagement; every write is owner-"
          "approved via the security gateway and verified on X before success is reported.",
    operations={
        "post_tweet": _x_write(text={"type": "string", "minLength": 1, "maxLength": 25000}, media_url=_STR,
                               _req=["text"]),
        "post_thread": _x_write(texts={"type": "array", "minItems": 1, "maxItems": 25,
                                       "items": {"type": "string", "minLength": 1, "maxLength": 25000}},
                                media_url=_STR, _req=["texts"]),
        "quote": _x_write(tweet_url=_URL, text={"type": "string", "minLength": 1, "maxLength": 25000},
                          media_url=_STR, _req=["tweet_url", "text"]),
        "reply": _x_write(tweet_url=_URL, reply_text={"type": "string", "minLength": 1, "maxLength": 25000},
                          _req=["tweet_url", "reply_text"]),
        "like": _x_write(tweet_url=_URL, _req=["tweet_url"]),
        "repost": _x_write(tweet_url=_URL, _req=["tweet_url"]),
        "bookmark": _x_write(tweet_url=_URL, _req=["tweet_url"]),
        "follow": _x_write(profile_url=_PROFILE, _req=["profile_url"]),
        "unfollow": _x_write(profile_url=_PROFILE, _req=["profile_url"]),
        "delete_tweet": _x_write(tweet_id=_URL, _req=["tweet_id"]),
    }))

register(AdapterSpec(
    name="telegram", version="1.0", capabilities=["send_message"],
    terms="Telegram Bot API: replies only to the private chat the owner linked; ~30 msg/s global, 1 msg/s per chat.",
    operations={
        "send_message": Operation(
            input={"type": "object", "required": ["chat_id", "text"], "additionalProperties": False,
                   "properties": {"chat_id": {"type": "string", "pattern": r"-?\d{1,20}"},
                                  "text": {"type": "string", "minLength": 1, "maxLength": 4096}}},
            output={"type": "object", "required": ["message_id"], "properties": {"message_id": {"type": "integer"}}},
            effect="external_write", idempotent=False, approval="owner_configured", timeout_s=20,
            rate_per_min=int(_f("ADAPTER_TELEGRAM_PER_MIN", 60))),
    }))

register(AdapterSpec(
    name="webhook", version="1.0", capabilities=["n8n_message", "n8n_ai_response"],
    terms="Outbound webhooks are HMAC-signed (N8N_WEBHOOK_SIGNING_KEY) and go only to the configured URL.",
    operations={
        "post": Operation(input={"type": "object"}, output={"type": "object"}, effect="external_write",
                          idempotent=False, approval="owner_configured", timeout_s=10,
                          rate_per_min=int(_f("ADAPTER_WEBHOOK_PER_MIN", 120))),
    }))

register(AdapterSpec(
    name="mcp", version="1.0", capabilities=["call"],
    terms="MCP tools run behind the agent security gateway (default-deny) and the browser/mcp bulkheads.",
    operations={
        "call": Operation(input={"type": "object", "required": ["tool"],
                                 "properties": {"tool": {"type": "string", "minLength": 1, "maxLength": 120},
                                                "server": _STR}},
                          output={"type": "object", "required": ["success"],
                                  "properties": {"success": {"type": "boolean"}, "error": _STR,
                                                 "data": {"type": "object"}}},
                          effect="external_write", idempotent=False, approval="security_gateway", timeout_s=300),
    }))


# ───────────────────────── implementations that live here ─────────────────────────
_session_local = threading.local()


def _http():
    """One pooled HTTP session per thread (keep-alive) instead of a new TCP+TLS handshake per message."""
    import requests

    s = getattr(_session_local, "s", None)
    if s is None:
        s = _session_local.s = requests.Session()
        s.mount("https://", requests.adapters.HTTPAdapter(pool_connections=4, pool_maxsize=8, max_retries=0))
    return s


def _telegram_send(chat_id: str, text: str, bot_token: str, _timeout: float = 20) -> Dict[str, Any]:
    import requests

    try:
        r = _http().post(f"https://api.telegram.org/bot{bot_token}/sendMessage",
                         json={"chat_id": chat_id, "text": text}, allow_redirects=False, timeout=_timeout)
    except requests.RequestException as exc:
        raise AdapterUnavailable(f"telegram unreachable ({type(exc).__name__})") from None
    try:
        data = r.json()
    except ValueError:
        data = {}
    if 400 <= r.status_code < 500 and r.status_code != 429:
        raise AdapterRejected(f"telegram refused ({r.status_code}): {str(data.get('description') or '')[:120]}")
    if not r.ok or not data.get("ok"):
        raise AdapterUnavailable(f"telegram error {r.status_code}")
    return {"message_id": (data.get("result") or {}).get("message_id")}


implement("telegram", "send_message", _telegram_send)
