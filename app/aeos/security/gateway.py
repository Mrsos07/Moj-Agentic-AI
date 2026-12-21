"""Agent authority is installed by authentication or a server-owned runtime job."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import re
import uuid

from app.aeos.security import ledger, policy
from app.aeos.security.data import clean, validate


@dataclass(frozen=True)
class Principal:
    user_id: int
    agent: str
    conversation: str
    correlation: str
    execution_id: str = ""
    execution_source: str = "internal"


current = ContextVar("agent_security_principal", default=None)


class AuthorizationDenied(PermissionError):
    """The requested action failed authorization or policy."""


def authenticated(user):
    """Install a fresh request identity immediately after successful bearer authentication."""
    request_id = uuid.uuid4().hex
    current.set(Principal(user.id, "", "", request_id, request_id, "http"))


def bind(user_id, agent="", conversation="", *, execution_id=None, source=None):
    parent = current.get()
    if type(user_id) is not int or user_id < 1:
        _deny("principal")
    if parent and (parent.user_id != user_id or (parent.agent and parent.agent != agent)):
        _deny("principal-mismatch", agent=agent)
    correlation = parent.correlation if parent else uuid.uuid4().hex
    return current.set(Principal(user_id, agent, conversation or (parent.conversation if parent else ""),
                                 correlation, execution_id or (parent.execution_id if parent else correlation),
                                 source or (parent.execution_source if parent else "internal")))


@contextmanager
def execution(user_id, agent="", conversation="", *, execution_id=None, source=None):
    token = bind(user_id, agent, conversation, execution_id=execution_id, source=source)
    try:
        yield
    finally:
        current.reset(token)


def _metadata(p, agent, action, verdict, *, source=None, execution_id=None):
    from app.core.observability import current_ids

    trace, _ = current_ids()
    correlation = p.correlation if p else uuid.uuid4().hex
    return {"execution_id": execution_id or (p.execution_id if p else "") or correlation,
            "agent_id": agent or (p.agent if p else "") or None,
            "user_id": p.user_id if p else None,
            "execution_source": source or (p.execution_source if p else "unauthenticated"),
            "action": action, "policy_decision": verdict.decision.value, "decision_reason": verdict.reason,
            "policy_version": policy.VERSION, "trace_id": correlation if trace == "-" else trace}


def audit_denial(reason, *, action=None, agent=None, source=None, execution_id=None):
    p = current.get()
    metadata = _metadata(p, agent, action or reason, policy.Verdict(policy.Decision.DENY, reason),
                         source=source, execution_id=execution_id)
    with ledger.transaction() as db:
        ledger.audit(db, p.correlation if p else metadata["trace_id"], metadata["user_id"],
                     metadata["action"], "deny", metadata=metadata)


def _deny(reason, *, action=None, agent=None, source=None, execution_id=None):
    audit_denial(reason, action=action, agent=agent, source=source, execution_id=execution_id)
    raise AuthorizationDenied("رفضت بوابة أمن الوكلاء العملية")


def owner(agent="", *, action=None, permission="own.manage"):
    from app.db import database
    from app.db.models import AIEmployee, User
    from app.auth.roles import has

    p = current.get()
    if not p or (p.agent and agent != p.agent):
        _deny("principal", action=action, agent=agent)
    with database.SessionLocal() as db:
        if not has(db.get(User, p.user_id), permission):
            _deny("rbac", action=action, agent=agent)
        if agent:
            row = db.get(AIEmployee, agent)
            if not row or row.user_id != p.user_id or row.status == "archived":
                _deny("ownership", action=action, agent=agent)
            return row
    return None


def _permitted(p, agent, action):
    """Operator policy can narrow the registered tool/role grant in each resource dimension."""
    import fnmatch
    path = os.environ.get("AGENT_SECURITY_POLICY")
    if not path:
        return True
    try:
        policy = json.loads(Path(path).read_text(encoding="utf-8"))
        keys = {"tenant": str(p.user_id), "user": str(p.user_id),
                "agent": agent or "coordinator", "workspace": agent or "chat"}
        if not isinstance(policy, dict) or not policy or set(policy) - keys.keys():
            return False
        for dimension, entries in policy.items():
            grants = entries.get(keys[dimension], entries.get("*", []))
            if not isinstance(grants, list) or not any(
                    isinstance(pattern, str) and fnmatch.fnmatchcase(action, pattern) for pattern in grants):
                return False
        return True
    except (OSError, ValueError, TypeError, AttributeError):
        return False


#: داخل دورة المحرك فقط (يضبطه ``runtime`` وحده): أدوات القراءة الخارجية المعلنة تعمل تلقائياً بلا موافقة،
#: والموافقة تبقى للتوجيه المباشر من المالك (المنسّق والواجهة)
_engine_cycle: ContextVar = ContextVar("aeos_engine_cycle", default=False)


def in_engine_cycle() -> bool:
    return bool(_engine_cycle.get())


def _decide(action, agent, arguments, *, batch=None, reserve_action=None, trusted_brief=False, engine_read=False):
    p = current.get()
    if not p or (p.agent and p.agent != agent):
        _deny("principal", action=action, agent=agent)
    if not _permitted(p, agent, action):
        _deny("action-policy", action=action, agent=agent)
    if clean(arguments) != arguments:
        _deny("credential", action=action, agent=agent)
    reviewed = batch is not None and _take_x_call(p, agent, *batch)
    reserved = False
    if reserve_action is not None and not reviewed:
        from ..runtime.journal import ActionReservationDenied

        try:
            reserved = reserve_action()
        except ActionReservationDenied as exc:
            audit_denial(exc.reason, action=action, agent=agent)
            raise AuthorizationDenied(str(exc)) from None
    verdict = policy.evaluate(action, reviewed_batch=reviewed, reserved_action=reserved, trusted_brief=trusted_brief,
                              engine_read=engine_read)
    if verdict.decision == policy.Decision.DENY:
        _deny(verdict.reason, action=action, agent=agent)
    ledger.decide(p.user_id, agent, p.conversation, action, arguments, p.correlation,
                  verdict.decision == policy.Decision.REQUIRE_APPROVAL, metadata=_metadata(p, agent, action, verdict))


def decision(action, agent, arguments):
    _decide(action, agent, arguments)


@contextmanager
def runtime(action, agent, tenant_id, event, *, execution_id=None, lease=None):
    """Bind a cycle to the admitted tenant and recheck the live employee record."""
    p = current.get()
    source = (event.source or "runtime").split(":", 1)[0]
    execution_id = execution_id or event.event_id
    if (event.employee_id not in (None, agent) or (event.requester_id is not None and event.requester_id != tenant_id)
            or (lease is not None and (lease.tenant_id != tenant_id or lease.employee_id != agent))
            or (p and p.user_id != tenant_id)):
        _deny("runtime-tenant-mismatch", action=action, agent=agent, source=source, execution_id=execution_id)
    delegated = p and p.agent and p.agent != agent
    if delegated:
        owner(p.agent, action="runtime.delegate")
        decision("runtime.delegate", p.agent, {"target_agent": agent})
    # Only the runtime can change agent scope, after checking tenant and delegation policy.
    token = current.set(replace(p, agent="")) if delegated else None
    try:
        with execution(tenant_id, agent, execution_id=execution_id, source=source):
            owner(agent, action=action)
            decision(action, agent, {"event_type": event.type.value})
            engine = _engine_cycle.set(True)
            try:
                yield
            finally:
                _engine_cycle.reset(engine)
    finally:
        if token is not None:
            current.reset(token)


def chat(name, args, spec, agent=""):
    action = "chat." + name
    owner(agent, action=action)
    try:
        validate(args, spec)
    except Exception:
        _deny("chat-schema", action=action, agent=agent)
    decision(action, agent, args)


def capability(name, context, arguments, required):
    agent = context.config.id
    action = "capability." + name
    row = owner(agent, action=action)
    if row.user_id != context.config.user_id or getattr(context.workspace, "employee_id", None) != agent:
        _deny("workspace", action=action, agent=agent)
    if not (set(required).issubset(context.config.mcp_servers) and
            set(required).issubset(json.loads(row.mcp_servers_json or "[]"))):
        _deny("capability-server", action=action, agent=agent)
    decision(action, agent, arguments)


_approved_x_calls = ContextVar("approved_x_calls", default=None)


@contextmanager
def x_batch(agent, label, tool, params):
    """Convey only the exact calls displayed in one human-approved batch to its worker."""
    from collections import Counter
    from threading import Lock
    import time
    row = owner(agent)
    if not row or label != (row.cookie_label or row.account_username) or not 1 <= len(params) <= 100:
        _deny("batch-account")
    action = "mcp.x." + tool
    if not _permitted(current.get(), agent, action):
        _deny("action-policy")
    decision("account.batch", agent, {"account": label, "tool": tool, "calls": params})
    principal = current.get()
    counts = Counter(ledger.fingerprint(item) for item in params)
    token = _approved_x_calls.set((principal, agent, label, tool, counts, Lock(), time.monotonic() + ledger.TTL))
    try:
        yield
    finally:
        _approved_x_calls.reset(token)


def _take_x_call(p, agent, label, tool, params):
    import time
    batch = _approved_x_calls.get()
    if not batch or batch[:4] != (p, agent, label, tool) or time.monotonic() >= batch[6]:
        return False
    key = ledger.fingerprint(params)
    with batch[5]:
        if not batch[4][key]:
            return False
        batch[4][key] -= 1
        return True


#: أدوات X تعرض بيانات كل الحسابات — مرفوضة دائماً عبر MCP (لوحة التحكم لا تعدّها أدوات فعّالة)
GLOBAL_ACCOUNT_TOOLS = frozenset({"list_cookies", "stats", "list_scheduled_posts"})


def effective_builtin_tools(server: str, tools) -> list:
    """أدوات خادم مدمج يمكن استدعاؤها فعلاً: لها عقد وسائط في ``builtin.FIELDS`` وليست مرفوضة دائماً."""
    from . import builtin

    contract = builtin.FIELDS.get(server, {})
    return [t for t in tools if t in contract and not (server in {"x", "playwright_x"} and t in GLOBAL_ACCOUNT_TOOLS)]


def mcp(server, request):
    p = current.get()
    name, tool = server.name, request.tool
    if tool not in server.tools or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,160}", tool):
        _deny("mcp-tool", action="mcp.call", agent=request.employee_id)
    agent, action = request.employee_id, "mcp." + name + "." + tool
    row = owner(agent, action=action)
    cfg = getattr(server, "cfg", None)
    if row:
        attached = json.loads(row.mcp_servers_json or "[]")
        rules = json.loads(row.business_rules_json or "{}")
        if cfg is not None:
            if (not cfg.get("enabled", True) or not (cfg.get("scope") or {}).get("employees")
                    or name in rules.get("tools_opt_out", []) or (cfg.get("private") and
                    (cfg.get("employee_id") != row.id or name not in attached))):
                _deny("mcp-scope", action=action, agent=agent)
        elif name not in attached and not (name == "search" and rules.get("web_search", True)):
            _deny("mcp-server", action=action, agent=agent)
    else:
        from app.aeos.mcp.catalog import coordinator_builtin_tools
        if cfg is None:
            if coordinator_builtin_tools().get(tool, {}).get("server") != name:
                _deny("coordinator-mcp", action=action, agent=agent)
        elif cfg.get("private") or not cfg.get("enabled") or not (cfg.get("scope") or {}).get("coordinator"):
            _deny("coordinator-mcp", action=action, agent=agent)
    if cfg is None:
        from . import builtin
        try:
            builtin.check(name, tool, request.params)
        except (ValueError, TypeError):
            _deny("builtin-schema", action=action, agent=agent)
    if name in {"x", "playwright_x"}:
        from app.auth.ownership import label_owner_ids
        label = request.context.get("cookie_label")
        if (not isinstance(label, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", label) or "cookie_label" in request.params or label_owner_ids(label) != {p.user_id}
                or (row and label != (row.cookie_label or row.account_username))):
            _deny("browser-account", action=action, agent=agent)
        if tool in GLOBAL_ACCOUNT_TOOLS:
            _deny("global-account-data", action=action, agent=agent)
        if tool == "delete_tweet" and str(request.params.get("expected_handle") or "").casefold() != (row.account_username.casefold() if row else None):
            _deny("delete-owner", action=action, agent=agent)
        if tool in {"cancel_scheduled_post", "schedule_post"}:
            from app.x.modules.db import get_scheduled_post
            existing = get_scheduled_post(request.params["event_id"])
            if (existing and existing["cookie_label"] != label) or (tool == "cancel_scheduled_post" and not existing):
                _deny("scheduled-owner", action=action, agent=agent)
    arguments = request.params
    batch = None
    reserve_action = None
    if name == "x":
        from . import x_actions

        arguments = {"account": label, "arguments": arguments}
        batch = (label, tool, request.params)
        reserve_action = x_actions.reservation(p, row, tool, label)
    _decide(action, agent, arguments, batch=batch, reserve_action=reserve_action)


def external(cfg, tool, args):
    p = current.get()
    agent = cfg.get("employee_id") if cfg.get("private") else (p.agent if p else "")
    row = owner(agent)
    if row:
        rules = json.loads(row.business_rules_json or "{}")
        registry_name = "ext_" + cfg["slug"]
        if registry_name in rules.get("tools_opt_out", []) or (cfg.get("private") and
                registry_name not in json.loads(row.mcp_servers_json or "[]")):
            _deny("external-attachment")
    spec = next((s for s in cfg.get("tools", []) if s.get("name") == tool), None)
    if (not (cfg.get("scope") or {}).get("employees" if agent else "coordinator")
            or (cfg.get("private") and (not p.agent or p.agent != cfg.get("employee_id")))):
        _deny("external-scope")
    if not spec or tool not in (cfg.get("allowed_tools") or []) or not cfg.get("enabled", True):
        _deny("external-allowlist")
    try:
        validate(args, spec.get("inputSchema"))
    except Exception:
        _deny("external-schema")
    # Third-party tool names and descriptions cannot attest to read-only behavior.
    import hashlib
    fingerprint = hashlib.sha256(json.dumps(cfg, sort_keys=True, default=str).encode()).hexdigest()
    trusted_brief = False
    if cfg["slug"] == "nawah_brief" and tool in policy.NAWAH_BRIEF_TOOLS:
        from .sandbox import is_bundled_brief

        trusted_brief = is_bundled_brief(cfg)
    engine_read = bool(agent) and in_engine_cycle() and (
        (cfg.get("tool_roles") or {}).get(tool) in policy.ENGINE_READ_ROLES or _in_usage_plan(cfg, tool))
    _decide("external." + cfg["slug"] + "." + tool, agent,
            {"arguments": args, "configuration": fingerprint}, trusted_brief=trusted_brief, engine_read=engine_read)

def _in_usage_plan(cfg, tool: str) -> bool:
    """أداة في خطة استخدام الخادم (رصد/بحث للقراءة فقط) — المحفوظة أو المعروفة (تُفحص لوحاتها قبل الحفظ).
    كانت أدوات trendsmcp (بلا أدوار معلنة) تطلب موافقة داخل الدورة لا يراها أحد، فيفشل الرصد والبحث بصمت."""
    try:
        from app.aeos.employee.tool_use import _known_plan, plan_tools

        return tool in plan_tools(cfg["slug"]) or tool in {p["tool"] for p in (_known_plan(cfg) or [])}
    except Exception:  # noqa: BLE001
        return False


def conversation(user_id, session_id, action, identifier=None):
    p = current.get()
    employee = owner(p.agent if p else "")
    if p.user_id != user_id or (employee and (not session_id or session_id not in {
            p.conversation, f"emp_{employee.account_username}"})):
        _deny("conversation-owner")
    decision("conversation." + action, p.agent, {"id": identifier, "session": session_id})


def memory(scopes, action, item=None):
    from app.db import database
    from app.db.models import Conversation

    if not scopes:
        _deny("memory-scope")
    p = current.get()
    for scope in scopes:
        kind, sep, identifier = scope.partition(":")
        if not sep or not identifier:
            _deny("memory-scope")
        if kind == "employee":
            owner(identifier)
        elif kind == "coordinator":
            owner()
            if identifier != str(p.user_id):
                _deny("memory-owner")
        elif kind == "conv" and identifier.isascii() and identifier.isdecimal():
            owner(p.agent if p else "")
            with database.SessionLocal() as db:
                conv = db.get(Conversation, int(identifier))
                if not conv or conv.user_id != p.user_id or (p.agent and (
                        not p.conversation or p.conversation != conv.session_id)):
                    _deny("conversation-owner")
        else:
            _deny("memory-scope")
    decision("memory." + action, p.agent, {"scopes": list(scopes), "item": item})


def carry(fn):
    """Capture request authority when scheduling a single background invocation."""
    from contextvars import copy_context
    from functools import partial
    return partial(copy_context().run, fn)

def account(action, label, arguments, *, user_id=None, creating=False):
    from app.auth.ownership import label_owner_ids
    p = current.get()
    row = owner(p.agent if p else "")
    owners = label_owner_ids(label)
    if ((user_id is not None and user_id != p.user_id) or
            (owners != {p.user_id} and not (creating and not owners)) or
            (row and label != (row.cookie_label or row.account_username))):
        _deny("account-owner")
    decision("account." + action, p.agent, {"account": label, **arguments})
    if creating:
        ledger.reserve_accounts(p.user_id, [label.casefold()])

def api_decision(action, agent, args, *, permission="own.manage"):
    from fastapi import HTTPException
    try:
        owner(agent, action=action, permission=permission)
        decision(action, agent, args)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from None

def login_accounts(user_id, accounts):
    from app.auth.ownership import label_owner_ids
    owner()
    p = current.get()
    if user_id != p.user_id or not 1 <= len(accounts) <= 100:
        _deny("login-owner")
    labels = []
    for item in accounts:
        label = item["username"].lower().lstrip("@")
        if not re.fullmatch(r"[a-z0-9_]{1,15}", label) or label_owner_ids(label) - {p.user_id}:
            _deny("login-account")
        labels.append(label)
    decision("account.login", "", {"accounts": labels, "input_digest": ledger.fingerprint(accounts)})
    ledger.reserve_accounts(user_id, labels)
