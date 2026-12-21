"""
جلسة X للموظف (كوكيز حسابه): إعادة الرفع داخل الموظف نفسه، واختبار صلاحيتها، وكشف أخطاء التفاعل.

- **إعادة الرفع** (``replace_session``): ملف كوكيز جديد لحساب **هذا الموظف** فقط (اسمه المرتبط به)، بتحقق
  مسبق (auth_token وct0، غير منتهية، نطاق x.com). فعل يطلبه المالك ⇒ يمرّ بموافقة البوابة (``account.replace_session``)
  كأي توجيه مباشر. بعد الحفظ يُختبر تلقائياً.
- **الاختبار** (``test_session``) — قراءة فقط: (1) فحص ملف الكوكيز (الأسماء والانتهاء) (2) فحص حيّ بالمتصفح
  (``playwright_x.check_session``: الدخول قائم / خرج / مقفل / معلّق) (3) أخطاء التفاعل الأخيرة من سجل الدورات
  مصنّفة (جلسة، موافقة، مهلة، بروكسي، كابتشا، عدم تأكيد).
- **آلياً في المحرك** (بلا موافقات): ``precheck`` قبل الدورة — جلسة معروفة بأنها منتهية لا تُهدر دورة (ويُعاد
  الفحص تلقائياً كل 6 ساعات أو فور رفع ملف جديد)؛ و``observe_cycle`` بعدها — خطأ يدل على الجلسة ⇒ فحص حيّ
  تلقائي (مرة كل 30 دقيقة) وإشعار المالك مرة عند تغيّر الحالة.

الحالة مشتركة بين العمليات (``shared_state``، namespace ``x_session``).
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("aeos.x_session")

COOKIES_DIR = Path(__file__).resolve().parents[2] / "x" / "cookies"
NS = "x_session"
BAD = ("expired", "locked", "suspended", "missing", "invalid")
RECHECK_BAD_SECONDS = 6 * 3600
OBSERVE_THROTTLE_SECONDS = 30 * 60
_HOLD_SECONDS = 30 * 24 * 3600

#: أنماط أخطاء التفاعل ← فئتها وتشخيصها
_ERROR_KINDS: List[Tuple[str, re.Pattern, str]] = [
    ("session", re.compile(r"(?i)no cookies|cookies? (expired|invalid)|logged ?out|/i/flow/login|/login\b|"
                           r"تسجيل الدخول|الكوكيز منتهية|ارفع(ها)? من «?حساباتي|غير مسجّل|401\b|auth_token"),
     "الجلسة: الكوكيز منتهية أو أُلغيت"),
    ("approval", re.compile(r"موافقة المالك|approval"), "موافقة معلّقة: فعل احتاج موافقة لم تُعطَ"),
    ("captcha", re.compile(r"(?i)captcha|كابتشا|cloudflare"), "كابتشا/حماية X"),
    ("proxy", re.compile(r"(?i)proxy|بروكسي|IP سعودي"), "البروكسي/الشبكة"),
    ("timeout", re.compile(r"(?i)timeout|مهلة"), "مهلة المتصفح أو انشغاله"),
    ("unconfirmed", re.compile(r"لم يتم تأكيد|unconfirmed"), "لم يتأكد وقوع الفعل على X"),
    ("locked", re.compile(r"(?i)/account/access|locked|suspended|معلّق|قفل"), "الحساب مقفل أو معلّق"),
]
_ADVICE = {
    "ok": "الجلسة صالحة.",
    "expired": "الكوكيز منتهية أو خرج الحساب — أعد رفع ملف كوكيز جديد من بطاقة الموظف (جلسة X).",
    "invalid": "ملف الكوكيز ناقص (لا auth_token أو ct0) — صدّره من جديد بعد تسجيل الدخول في المتصفح ثم أعد رفعه.",
    "missing": "لا يوجد ملف كوكيز لهذا الحساب — ارفع ملف الكوكيز من بطاقة الموظف.",
    "locked": "X قفل الحساب ويطلب تحققاً — افتحه في متصفحك وأكمل التحقق، ثم صدّر الكوكيز وأعد رفعها.",
    "suspended": "الحساب معلّق على X — لا تنفع إعادة رفع الكوكيز حتى يُرفع التعليق.",
    "unknown": "تعذّر الفحص الحيّ الآن (المتصفح مشغول أو X بطيء) — يُعاد تلقائياً لاحقاً.",
}
_lock = threading.Lock()
_last_observe: Dict[str, float] = {}


def label_of(cfg) -> str:
    return (getattr(cfg, "cookie_label", "") or getattr(cfg, "account_username", "") or "").strip()


def cookie_path(cfg) -> Path:
    from app.x.modules.utils import safe_label

    return COOKIES_DIR / f"{safe_label(label_of(cfg))}.json"


# ─────────────────────────── ملف الكوكيز ───────────────────────────
def inspect_state(state: Optional[Dict[str, Any]], now: Optional[float] = None) -> Dict[str, Any]:
    """فحص بلا شبكة: الأسماء الأساسية وانتهاء auth_token. لا يعيد أي قيمة سرّية."""
    now = now or time.time()
    cookies = [c for c in (state or {}).get("cookies") or [] if isinstance(c, dict)]
    by = {c.get("name"): c for c in cookies}
    problems: List[str] = []
    auth = by.get("auth_token")
    if not auth or not auth.get("value"):
        problems.append("لا يوجد auth_token")
    if not (by.get("ct0") or {}).get("value"):
        problems.append("لا يوجد ct0")
    domains = {str(c.get("domain") or "").lstrip(".").lower() for c in cookies}
    if cookies and not any(d.endswith(("x.com", "twitter.com")) for d in domains):
        problems.append("الكوكيز ليست لنطاق x.com")
    expires = float((auth or {}).get("expires") or -1)
    expired = expires > 0 and expires < now
    if expired:
        problems.append("auth_token منتهي الصلاحية")
    return {"count": len(cookies), "has_auth_token": bool(auth), "has_ct0": "ct0" in by,
            "auth_expires_at": datetime.fromtimestamp(expires, timezone.utc).isoformat() if expires > 0 else None,
            "days_left": round((expires - now) / 86400, 1) if expires > 0 else None,
            "expired": expired, "problems": problems}


def validate_upload(raw: Any) -> Dict[str, Any]:
    """ملف مرفوع ← حالة Playwright صالحة، أو ValueError برسالة واضحة."""
    from app.api.x_routes import _convert_to_playwright_format

    try:
        state = _convert_to_playwright_format(raw)
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError(f"صيغة الكوكيز غير معروفة: {exc}") from None
    report = inspect_state(state)
    if report["problems"]:
        raise ValueError("ملف الكوكيز غير صالح: " + "، ".join(report["problems"]))
    return state


def _load(cfg) -> Optional[Dict[str, Any]]:
    return _load_path(cookie_path(cfg))


def _load_path(path: Path) -> Optional[Dict[str, Any]]:
    from app.aeos.security.sealed import load_browser_state

    if not path.exists():
        return None
    try:
        return load_browser_state(path)
    except Exception:  # noqa: BLE001 - ملف تالف ⇒ كأنه غير صالح
        return {}


# ───────────── أين الكوكيز والمتصفح؟ (فصل الخدمات P0-7) ─────────────
#: حاوية الـAPI بلا حجم الكوكيز ولا متصفح — هما في browser وworker. قيس على الإنتاج 2026-12-16: الفحص الحيّ من
#: البطاقة «Chromium distribution 'chrome' is not found»، والرفع كان يكتب الملف داخل حاوية الـAPI فلا يراه العمال.
def remote() -> bool:
    from app.core import service_runtime as SR

    return SR.split() and not (SR.has("browser") or SR.has("workers"))


def _xsuite(method: str, endpoint: str, **kw) -> Dict[str, Any]:
    from app.services import x_bridge

    return x_bridge._api_call(method, endpoint, **kw)


def local_check(label: str, *, live: bool = True, lock_timeout: float = 25.0) -> Dict[str, Any]:
    """في العملية التي تملك الكوكيز والمتصفح (X Suite في دور browser): فحص الملف + دخول حيّ. لا قيم سرّية."""
    from app.aeos.mcp.catalog import mcp_module
    from app.x.modules.utils import safe_label

    path = COOKIES_DIR / f"{safe_label(label)}.json"
    state = _load_path(path)
    out: Dict[str, Any] = {"exists": state is not None, "cookies": inspect_state(state) if state is not None else None,
                           "live": None, "file_mtime": path.stat().st_mtime if path.exists() else None}
    if live and state is not None and not out["cookies"]["problems"]:
        try:
            out["live"] = mcp_module("playwright_x", "server.py").PlaywrightXMCP()._check_session(
                str(path), headless=True, lock_timeout=lock_timeout)
        except Exception as exc:  # noqa: BLE001
            out["live"] = {"state": "unknown", "logged_in": False, "error": str(exc)[:200]}
    return out


def exists(label: str) -> bool:
    from app.x.modules.utils import safe_label

    if not remote():
        return (COOKIES_DIR / f"{safe_label(label)}.json").exists()
    r = _xsuite("POST", "/api/session/check", json={"label": label, "live": False}, timeout=30)
    if not r.get("success"):
        raise RuntimeError(f"تعذّر الوصول لخدمة المتصفح: {r.get('message')}")
    return bool(r.get("exists"))


def local_files() -> List[Dict[str, Any]]:
    if not COOKIES_DIR.exists():
        return []
    return [{"label": f.stem, "filename": f.name, "created_at": datetime.fromtimestamp(f.stat().st_ctime).isoformat()}
            for f in sorted(COOKIES_DIR.glob("*.json"))]


def local_delete(label: str) -> bool:
    from app.x.modules.utils import safe_label

    path = COOKIES_DIR / f"{safe_label(label)}.json"
    if not path.exists():
        return False
    path.unlink()
    try:
        from app.x.modules.db import delete_cookie, get_cookie_by_label

        row = get_cookie_by_label(path.stem)
        if row:
            delete_cookie(int(row["id"]))
    except Exception:  # noqa: BLE001 - سجل X Suite تحسين؛ الملف هو المرجع
        pass
    return True


def list_files() -> List[Dict[str, Any]]:
    """ملفات الجلسات حيث تُقرأ فعلاً (محلياً أو من خدمة المتصفح)."""
    if not remote():
        return local_files()
    r = _xsuite("GET", "/api/session/labels", timeout=20)
    if not r.get("success"):
        raise RuntimeError(f"تعذّر الوصول لخدمة المتصفح: {r.get('message')}")
    return list(r.get("files") or [])


def delete_state(label: str) -> bool:
    if not remote():
        return local_delete(label)
    r = _xsuite("POST", "/api/session/delete", json={"label": label}, timeout=20)
    if not r.get("success"):
        raise RuntimeError(f"تعذّر حذف الجلسة في خدمة المتصفح: {r.get('message')}")
    return bool(r.get("deleted"))


def store_state(label: str, state: Dict[str, Any], *, replace: bool) -> str:
    """احفظ حالة Playwright للحساب حيث تُقرأ فعلاً (حجم الكوكيز). يعيد اسم الملف."""
    from app.aeos.security.sealed import save_browser_state
    from app.x.modules.utils import safe_label

    name = safe_label(label)
    if not remote():
        COOKIES_DIR.mkdir(parents=True, exist_ok=True)
        save_browser_state(COOKIES_DIR / f"{name}.json", state, replace=replace)
        return f"{name}.json"
    from app.services import x_bridge

    r = _xsuite("POST", "/api/cookies/upload", data={"label": name}, timeout=30,
                headers={"Authorization": f"Bearer {x_bridge.XSUITE_TOKEN}"},
                files={"file": ("cookies.json", json.dumps(state).encode("utf-8"), "application/json")})
    if not r.get("success"):
        raise RuntimeError(f"تعذّر حفظ الكوكيز في خدمة المتصفح: {r.get('message') or r.get('error')}")
    return str(r.get("filename") or f"{name}.json")


# ─────────────────────────── أخطاء التفاعل ───────────────────────────
def classify_error(error: str) -> str:
    for kind, pattern, _ in _ERROR_KINDS:
        if error and pattern.search(error):
            return kind
    return "other"


def recent_interactions(employee_id: str, hours: int = 48) -> Dict[str, Any]:
    """أفعال X في سجل الدورات الأخير: نجاح/فشل لكل قدرة وتصنيف الأخطاء."""
    from app.db.database import SessionLocal
    from app.db.models import ExecutionLogRecord

    since = datetime.utcnow() - timedelta(hours=hours)
    out: Dict[str, Any] = {"hours": hours, "cycles": 0, "succeeded": 0, "failed": 0, "by_kind": {},
                           "by_capability": {}, "examples": []}
    with SessionLocal() as db:
        rows = (db.query(ExecutionLogRecord.outcome)
                .filter(ExecutionLogRecord.employee_id == employee_id, ExecutionLogRecord.phase == "cycle",
                        ExecutionLogRecord.created_at >= since)
                .order_by(ExecutionLogRecord.created_at.desc()).limit(200).all())
    for (raw,) in rows:
        try:
            o = json.loads(raw) if isinstance(raw, str) else (raw or {})
        except ValueError:
            continue
        out["cycles"] += 1
        for r in (o.get("results") if isinstance(o, dict) else o) or []:
            if not isinstance(r, dict) or r.get("capability") in (None, "wait"):
                continue
            cap = str(r.get("capability"))
            row = out["by_capability"].setdefault(cap, {"succeeded": 0, "failed": 0})
            if r.get("status") == "succeeded":
                out["succeeded"] += 1
                row["succeeded"] += 1
            elif r.get("status") in ("failed", "error") or r.get("error"):
                out["failed"] += 1
                row["failed"] += 1
                kind = classify_error(str(r.get("error") or ""))
                out["by_kind"][kind] = out["by_kind"].get(kind, 0) + 1
                if len(out["examples"]) < 5:
                    out["examples"].append({"capability": cap, "kind": kind,
                                            "error": re.sub(r"[a-f0-9]{32}", "…", str(r.get("error") or ""))[:160]})
    return out


# ─────────────────────────── الاختبار والحالة ───────────────────────────
def _live_check(cfg, lock_timeout: float) -> Dict[str, Any]:
    from app.aeos.bootstrap import get_platform
    from app.aeos.mcp.base import MCPRequest
    from app.aeos.mcp.registry import MCPRegistry

    mcp = get_platform().container.resolve(MCPRegistry)
    res = mcp.call(MCPRequest.for_x_read(cfg, "check_session", {"headless": True, "lock_timeout": lock_timeout}))
    if not res.success:
        return {"state": "unknown", "logged_in": False, "error": str(res.error)[:200]}
    return {k: res.data.get(k) for k in ("state", "logged_in", "handle", "url")}


def _probe(cfg, live: bool, lock_timeout: float, live_fn) -> Dict[str, Any]:
    """الملف + الفحص الحيّ: محلياً حيث الكوكيز والمتصفح، وإلا عبر خدمة المتصفح (X Suite)."""
    if live_fn is None and remote():
        r = _xsuite("POST", "/api/session/check", timeout=lock_timeout + 120,
                    json={"label": label_of(cfg), "live": live, "lock_timeout": lock_timeout})
        if not r.get("success"):
            return {"exists": True, "cookies": {"problems": [], "expired": False}, "file_mtime": None,
                    "live": {"state": "unknown", "logged_in": False,
                             "error": f"خدمة المتصفح: {str(r.get('message') or r.get('error'))[:160]}"}}
        return r
    state = _load(cfg)
    out = {"exists": state is not None, "cookies": inspect_state(state) if state is not None else None,
           "live": None, "file_mtime": _mtime(cfg)}
    if live and state is not None and not out["cookies"]["problems"]:
        out["live"] = (live_fn or _live_check)(cfg, lock_timeout)
    return out


def test_session(cfg, *, live: bool = True, lock_timeout: float = 25.0, live_fn=None) -> Dict[str, Any]:
    """اختبار قراءة فقط ويحفظ الحالة. ``live_fn`` للاختبارات."""
    probe = _probe(cfg, live, lock_timeout, live_fn)
    cookies = probe.get("cookies")
    report: Dict[str, Any] = {"account": label_of(cfg), "checked_at": datetime.now(timezone.utc).isoformat(),
                              "cookies": cookies, "live": probe.get("live"), "file_mtime": probe.get("file_mtime")}
    if not probe.get("exists"):
        status = "missing"
    elif cookies["problems"] and not cookies["expired"]:
        status = "invalid"
    elif cookies["expired"]:
        status = "expired"
    else:
        status = "unknown"
        if report["live"]:
            status = {"ok": "ok", "logged_out": "expired", "locked": "locked",
                      "suspended": "suspended"}.get(report["live"].get("state"), "unknown")
            seen = str(report["live"].get("handle") or "").lower()
            if status == "ok" and seen and seen != str(getattr(cfg, "account_username", "")).lower():
                report["handle_mismatch"] = seen      # يوزر الحساب تغيّر على X (لا يُبطل الجلسة)
    try:
        report["interactions"] = recent_interactions(cfg.id)
    except Exception:  # noqa: BLE001 - السجل تحسين للتشخيص
        report["interactions"] = None
    report["status"] = status
    report["advice"] = _ADVICE.get(status, "")
    inter = report.get("interactions") or {}
    if status == "ok" and (inter.get("by_kind") or {}).get("session"):
        report["advice"] += " أخطاء جلسة سابقة في السجل قبل هذا الفحص — إن تكررت أعد رفع الكوكيز."
    _save(cfg, report)
    return report


def _mtime(cfg) -> Optional[float]:
    try:
        return cookie_path(cfg).stat().st_mtime
    except OSError:
        return None


def _save(cfg, report: Dict[str, Any]) -> None:
    from app.services import shared_state as SS

    prev = status(cfg.id) or {}
    report.setdefault("notified_status", prev.get("notified_status"))
    SS.put(NS, cfg.id, report, ttl=_HOLD_SECONDS, user_id=getattr(cfg, "user_id", None))


def status(employee_id: str) -> Optional[Dict[str, Any]]:
    from app.services import shared_state as SS

    try:
        return SS.get(NS, employee_id)
    except Exception:  # noqa: BLE001
        return None


def summary(employee_id: str) -> Optional[Dict[str, Any]]:
    """لبطاقة الموظف: الحالة ووقت الفحص والنصيحة وأيام الصلاحية — بلا تفاصيل."""
    s = status(employee_id)
    if not s:
        return None
    return {"status": s.get("status"), "checked_at": s.get("checked_at"), "advice": s.get("advice"),
            "days_left": (s.get("cookies") or {}).get("days_left"), "handle_mismatch": s.get("handle_mismatch")}


# ─────────────────────────── إعادة الرفع (بطلب المالك) ───────────────────────────
def replace_session(cfg, raw: Any, user_id: int, *, live: bool = True, live_fn=None) -> Dict[str, Any]:
    """يستبدل كوكيز حساب هذا الموظف بعد التحقق ثم يختبرها. الموافقة عبر البوابة (توجيه المالك المباشر)."""
    from app.api.x_routes import _register_owner
    from app.aeos.security import gateway
    from app.aeos.security.ledger import fingerprint

    label = label_of(cfg)
    if not label:
        raise ValueError("الموظف غير مرتبط بحساب X")
    if getattr(cfg, "user_id", None) != user_id:
        raise PermissionError("الموظف ليس من موظفيك")
    state = validate_upload(raw)
    path = cookie_path(cfg)
    replacing = exists(path.stem)
    gateway.account("replace_session" if replacing else "create_session", path.stem,
                    {"fingerprint": fingerprint(raw), "employee": cfg.id}, user_id=user_id, creating=not replacing)
    store_state(path.stem, state, replace=replacing)
    try:
        _register_owner(path.stem, path.name, user_id)
    except Exception:  # noqa: BLE001
        logger.exception("account ownership registration failed for %s", path.stem)
    report = test_session(cfg, live=live, live_fn=live_fn)
    report["replaced"] = True
    return report


# ─────────────────────────── آلياً في المحرك ───────────────────────────
def precheck(cfg, *, live_fn=None) -> Optional[str]:
    """قبل دورة المحرك: سبب لتخطيها إن كانت الجلسة معروفة بأنها غير صالحة، أو None. يعيد الفحص تلقائياً
    إن مرّت 6 ساعات أو رُفع ملف كوكيز جديد بعد آخر فحص — بلا أي موافقة (قراءة فقط)."""
    s = status(cfg.id)
    if not s or s.get("status") not in BAD:
        return None
    age = time.time() - _ts(s.get("checked_at"))
    if age >= RECHECK_BAD_SECONDS or (_mtime(cfg) or 0) > float(s.get("file_mtime") or 0):
        s = test_session(cfg, live_fn=live_fn)
        if s["status"] not in BAD:
            return None
    notify(cfg, s)
    return f"جلسة X غير صالحة ({s['status']}): {s.get('advice', '')}"


def is_session_error(report: Dict[str, Any]) -> bool:
    for r in report.get("results") or []:
        if isinstance(r, dict) and r.get("status") != "succeeded" and classify_error(str(r.get("error") or "")) in (
                "session", "locked"):
            return True
    return False


def observe_cycle(cfg, report: Dict[str, Any], *, live_fn=None, background: bool = True) -> bool:
    """بعد الدورة: خطأ يدل على الجلسة ⇒ فحص حيّ تلقائي (مرة كل 30 دقيقة) وإشعار عند التغيّر."""
    if not is_session_error(report):
        return False
    with _lock:
        if time.time() - _last_observe.get(cfg.id, 0) < OBSERVE_THROTTLE_SECONDS:
            return False
        _last_observe[cfg.id] = time.time()

    def run():
        try:
            notify(cfg, test_session(cfg, live_fn=live_fn))
        except Exception:  # noqa: BLE001
            logger.exception("automatic session check failed for %s", cfg.id)

    if background:
        from app.aeos.security.gateway import carry

        threading.Thread(target=carry(run), daemon=True).start()
    else:
        run()
    return True


def notify(cfg, report: Dict[str, Any]) -> bool:
    """رسالة للمالك مرة واحدة لكل تغيّر حالة سيئة (لا إزعاج كل دورة)."""
    st = report.get("status")
    if st not in BAD or report.get("notified_status") == st:
        return False
    report["notified_status"] = st
    _save(cfg, report)
    try:
        from app.aeos.services.employee_data import _push

        _push(getattr(cfg, "user_id", None),
              f"🔐 **جلسة X لـ @{cfg.account_username}: {_STATUS_LABEL.get(st, st)}**\n{report.get('advice', '')}\n"
              "أوقفتُ أفعاله على X حتى تُصلح الجلسة (أفحصها تلقائياً كل 6 ساعات وفور رفع ملف جديد).", cfg)
    except Exception:  # noqa: BLE001
        logger.debug("session notification skipped", exc_info=True)
    return True


_STATUS_LABEL = {"ok": "صالحة ✅", "expired": "منتهية ⛔", "invalid": "ملف غير صالح ⛔", "missing": "لا ملف كوكيز ⛔",
                 "locked": "الحساب مقفل ⛔", "suspended": "الحساب معلّق ⛔", "unknown": "تعذّر الفحص ⚠️"}


def _ts(iso: Optional[str]) -> float:
    try:
        return datetime.fromisoformat(str(iso)).timestamp()
    except (TypeError, ValueError):
        return 0.0


def format_report(report: Dict[str, Any]) -> str:
    """تقرير مقروء للشات."""
    c = report.get("cookies") or {}
    live = report.get("live") or {}
    inter = report.get("interactions") or {}
    lines = [f"🔐 **جلسة X لـ @{report.get('account', '')}: {_STATUS_LABEL.get(report.get('status'), report.get('status'))}**"]
    if c:
        lines.append(f"• الكوكيز: {c.get('count', 0)} — auth_token {'✓' if c.get('has_auth_token') else '✗'}، ct0 "
                     f"{'✓' if c.get('has_ct0') else '✗'}"
                     + (f"، تنتهي بعد {c['days_left']} يوماً" if c.get("days_left") is not None else ""))
    if live:
        lines.append(f"• الفحص الحيّ: {live.get('state')}" + (f" (@{live['handle']})" if live.get("handle") else "")
                     + (f" — {live['error']}" if live.get("error") else ""))
    if report.get("handle_mismatch"):
        lines.append(f"• تنبيه: يوزر الحساب على X الآن @{report['handle_mismatch']}")
    if inter:
        lines.append(f"• آخر {inter.get('hours')} ساعة: {inter.get('succeeded', 0)} فعل نجح، {inter.get('failed', 0)} فشل")
        for kind, n in sorted((inter.get("by_kind") or {}).items(), key=lambda kv: -kv[1])[:4]:
            label = next((d for k, _, d in _ERROR_KINDS if k == kind), "أخرى")
            lines.append(f"  – {label}: {n}")
    lines.append(report.get("advice") or "")
    return "\n".join(x for x in lines if x)
