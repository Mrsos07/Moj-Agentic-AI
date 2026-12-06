"""Feature flags: turn a risky change on/off (or roll it out to a share of users) without a redeploy.

Resolution order for ``enabled(name, user_id=None)``:
1. admin override in PostgreSQL ``shared_state`` (namespace ``feature_flag``) — set via ``PUT /api/aeos/flags/{name}``,
   visible to every process within ``FEATURE_FLAG_CACHE_SECONDS`` (5);
2. env ``FEATURE_<NAME>`` (``1/0/true/false/on/off`` or a rollout percentage ``25%``);
3. the registered default.
A percentage rollout is sticky per user (hash of flag+user), so a user does not flip between variants.
Unknown flags are OFF. Every change is written to the audit log with who changed it.
"""
from __future__ import annotations

import hashlib
import logging
import os
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger("moj.feature_flags")


@dataclass(frozen=True)
class Flag:
    name: str
    default: Any          # True/False or "NN%"
    description: str
    env_alias: str = ""   # older env switch kept working (e.g. BROWSER_POOL)


FLAGS: Dict[str, Flag] = {f.name: f for f in (
    Flag("browser_pool", True, "X browser tasks on the reusable browser pool (else: new browser per action behind one lock)",
         env_alias="BROWSER_POOL"),
    Flag("llm_task_routing", True, "LLM_ROUTE_<TASK> model routing in the LLM gateway"),
    Flag("llm_fallback_models", True, "LLM_FALLBACK_MODELS chain when the primary model is unavailable"),
    Flag("ops_alerts_in_ui", True, "in-process alert evaluation on GET /api/aeos/ops"),
)}

_cache: Dict[str, Tuple[float, Any]] = {}


def _parse(raw: Any) -> Any:
    if isinstance(raw, bool) or raw is None:
        return raw
    s = str(raw).strip().lower()
    if s.endswith("%"):
        try:
            return f"{max(0, min(100, int(float(s[:-1]))))}%"
        except ValueError:
            return None
    if s in ("1", "true", "on", "yes"):
        return True
    if s in ("0", "false", "off", "no"):
        return False
    return None


def _override(name: str) -> Any:
    hit = _cache.get(name)
    ttl = float(os.getenv("FEATURE_FLAG_CACHE_SECONDS", "5") or 5)
    if hit and time.monotonic() - hit[0] < ttl:
        return hit[1]
    value = None
    try:
        from app.services import shared_state as SS

        stored = SS.get("feature_flag", name)
        value = _parse(stored.get("value")) if isinstance(stored, dict) else None
    except Exception:  # noqa: BLE001 - no DB (tests/CLI/X Suite cold start): fall back to env/default
        value = None
    _cache[name] = (time.monotonic(), value)
    return value


def value(name: str) -> Any:
    flag = FLAGS.get(name)
    if flag is None:
        return False
    v = _override(name)
    if v is None:
        v = _parse(os.getenv(f"FEATURE_{name.upper()}"))
    if v is None and flag.env_alias:
        v = _parse(os.getenv(flag.env_alias))
    return flag.default if v is None else v


def enabled(name: str, user_id: Optional[int] = None) -> bool:
    v = value(name)
    if isinstance(v, str) and v.endswith("%"):
        pct = int(v[:-1])
        if user_id is None:
            return pct >= 100
        bucket = int(hashlib.sha256(f"{name}:{user_id}".encode()).hexdigest(), 16) % 100
        return bucket < pct
    return bool(v)


def set_override(name: str, raw: Any, actor: str) -> Any:
    if name not in FLAGS:
        raise KeyError(name)
    parsed = _parse(raw) if raw is not None else None
    if raw is not None and parsed is None:
        raise ValueError("value must be true/false or a percentage like 25%")
    from app.services import shared_state as SS

    if parsed is None:
        SS.delete_key("feature_flag", name)
    else:
        SS.put("feature_flag", name, {"value": parsed, "by": actor, "at": time.time()})
    _cache.pop(name, None)
    logger.warning("feature flag %s set to %s by %s", name, parsed, actor)
    return parsed


def snapshot() -> Dict[str, Dict[str, Any]]:
    return {n: {"value": value(n), "default": f.default, "override": _override(n),
                "env": os.getenv(f"FEATURE_{n.upper()}") or (os.getenv(f.env_alias) if f.env_alias else None),
                "description": f.description} for n, f in FLAGS.items()}
