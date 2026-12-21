"""
متصفح X الخفي: Patchright (Playwright مُرقَّع ضد الكشف) يقود Google Chrome المثبَّت.

قيس على هذا الجهاز (2026-10-25، Chrome 155) قبل التغيير — Playwright 1.46 + UA سياق ثابت:
  deviceandbrowserinfo.com «You are a bot!» (hasWebdriverTrue, isAutomatedWithCDP,
  isAutomatedWithCDPInWebWorker) · sannysoft: WebDriver present · CreepJS 67% headless، و
  «HeadlessChrome/155» يتسرّب من الـWorkers · رأس User-Agent يقول Chrome/142 (النشر/الحذف
  Chrome/120) بينما sec-ch-ua يقول 155.
بعده — Patchright + Chrome + UA على مستوى المتصفح مشتق من نسخته الفعلية:
  «You are human!» بلا أي علامة · sannysoft كله ناجح · CreepJS 0% headless و0% stealth.

القواعد:
- كل متصفح لـX يُطلق من ``launch()`` هنا، وكل سياق يمر بـ``context_options()``.
- لا UA مكتوب يدوياً: يُشتق من نسخة Chrome الفعلية ويُمرَّر بـ``--user-agent`` فيصل
  الـWorkers وService Worker (UA السياق لا يصلها). في الوضع المرئي لا يُلمس UA أصلاً.
- لا أعلام تُضعف الأمان: ``--disable-web-security`` يلغي سياسة نفس المصدر (أي صفحة تقرأ
  x.com بكوكيز الحساب)، و``--no-sandbox`` يلغي عزل العارض — إلا root على لينكس (Docker)
  حيث لا يعمل Chrome بدونه.
- ``evaluate`` في Patchright يعمل في عالم معزول (يرى DOM لا متغيرات الصفحة)؛ ما يحتاج
  متغيرات الصفحة نفسها (callbacks الكابتشا) يمر عبر ``main_world_evaluate``.

مكتبة قياسية فقط (+ patchright/playwright): يُحمَّل بالمسار من عمليات لا ترى حزمة app.
"""
from __future__ import annotations

import importlib.util
import inspect
import logging
import os
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

_log = logging.getLogger("moj.stealth_browser")

#: أعطال شبكة عابرة قبل أي رد (نفق البروكسي السكني ينقطع أحياناً) — إعادة التنقّل آمنة
TRANSIENT_NET_ERRORS = (
    "ERR_CONNECTION_CLOSED", "ERR_CONNECTION_RESET", "ERR_EMPTY_RESPONSE",
    "ERR_TUNNEL_CONNECTION_FAILED", "ERR_PROXY_CONNECTION_FAILED", "ERR_TIMED_OUT",
    "ERR_CONNECTION_TIMED_OUT", "ERR_NETWORK_CHANGED", "ERR_SOCKET_NOT_CONNECTED",
)

#: شاشات شائعة؛ تُختار أصغرها التي تتسع للنافذة مع شريط المتصفح (Playwright يجعل الشاشة
#: = نافذة العرض افتراضياً، وهذا لا يحدث في متصفح حقيقي)
_SCREENS = ((1920, 1080), (2560, 1440), (3840, 2160))

_versions: Dict[tuple, str] = {}
_lock = threading.Lock()
_warned: List[bool] = []


def _driver_present(package: str) -> bool:
    """ملف تشغيل المتصفح داخل الحزمة موجود؟ (Kaspersky حذفه مرة بعد تثبيت pip)."""
    try:
        spec = importlib.util.find_spec(package)
    except (ImportError, ValueError):
        return False
    if spec is None or not spec.origin:
        return False
    driver = Path(spec.origin).parent / "driver"
    return (driver / ("node.exe" if sys.platform == "win32" else "node")).exists()


_cloak_broken: List[str] = []
_cloak_probe: List[bool] = []


def _cloak_binary_runs() -> bool:
    """يُقاس مرة لكل عملية **قبل** اختيار المحرّك: ``chrome --version`` للملف نفسه. على ويندوز مع
    Kaspersky يُقتل فوراً (0xC0E90002) فيُختار Patchright من البداية — لا Playwright عادي بعلامات Patchright."""
    import subprocess

    with _lock:
        if not _cloak_probe:
            ok = False
            try:
                from cloakbrowser.download import ensure_binary

                path = ensure_binary()
                ok = subprocess.run([str(path), "--version"], capture_output=True, timeout=30).returncode == 0
                if not ok:
                    _cloak_broken.append(f"{path} --version exited abnormally")
            except Exception as e:  # noqa: BLE001
                _cloak_broken.append(f"{type(e).__name__}: {str(e).splitlines()[0][:160] if str(e) else ''}")
            if not ok:
                _log.error("CloakBrowser لا يعمل هنا (%s) — متصفح X يعمل بـPatchright + Chrome المثبّت. على "
                           "ويندوز مع Kaspersky استثنِ مجلد ~/.cloakbrowser", _cloak_broken[-1] if _cloak_broken else "")
            _cloak_probe.append(ok)
        return _cloak_probe[0]


def cloak_available() -> bool:
    """CloakBrowser مثبّت ومعه مفتاح، وملفه التنفيذي يعمل على هذا الجهاز."""
    if _cloak_broken or importlib.util.find_spec("cloakbrowser") is None:
        return False
    keyed = bool(os.getenv("CLOAKBROWSER_LICENSE_KEY", "").strip()) or (
        Path(os.getenv("CLOAKBROWSER_CACHE_DIR") or Path.home() / ".cloakbrowser") / "license.key").exists()
    return keyed and _cloak_binary_runs()


def engine() -> str:
    """``cloak`` (CloakBrowser: Chromium مرقّع على مستوى C++، الافتراضي متى توفّر مع مفتاحه)، ثم
    ``patchright``، ثم ``playwright``. ``X_BROWSER_ENGINE`` يفرض أحدها."""
    forced = (os.getenv("X_BROWSER_ENGINE") or "").strip().lower()
    if forced in ("cloak", "cloakbrowser", "") and cloak_available():
        return "cloak"
    if forced == "playwright":
        return "playwright"
    if _driver_present("patchright"):
        return "patchright"
    installed = importlib.util.find_spec("patchright") is not None
    if installed and _driver_present("playwright") and not _warned:
        _warned.append(True)
        _log.warning("ملف تشغيل Patchright مفقود (مضاد فيروسات حذفه؟) — متصفح X يعمل بـPlaywright "
                     "العادي وهو قابل للكشف. أعد التثبيت: pip install --force-reinstall "
                     "--no-deps patchright، واستثنِ مجلد venv من الفحص.")
        return "playwright"
    if not installed and not _warned:
        _warned.append(True)
        _log.warning("patchright غير مثبّت — متصفح X يعمل بـPlaywright العادي وهو قابل للكشف. "
                     "ثبّته: pip install -r requirements.txt")
    return "patchright"


def sync_playwright():
    """``sync_playwright()`` للمحرّك الفعّال — نفس واجهة Playwright حرفياً."""
    if engine() == "patchright":
        from patchright.sync_api import sync_playwright as factory
    else:
        # CloakBrowser يقوده Playwright العادي: التخفّي في الملف التنفيذي نفسه لا في المحرّك
        from playwright.sync_api import sync_playwright as factory
    return factory()


# ─────────────── CloakBrowser: جلسات محدودة بالترخيص عبر كل العمليات ───────────────
def _slots() -> int:
    try:
        return max(int(os.getenv("CLOAKBROWSER_MAX_SESSIONS", "1")), 1)
    except ValueError:
        return 1


def _lock_dir() -> Path:
    base = os.getenv("MOJ_DATA_DIR") or str(Path(__file__).resolve().parents[2] / "data")
    path = Path(base) / "cloakbrowser_sessions"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _try_lock(fh) -> bool:
    try:
        if sys.platform == "win32":
            import msvcrt
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _acquire_seat(timeout_s: float):
    """مقعد جلسة (قفل ملف في مجلد البيانات المشترك بين الحاويات): المفتاح المجاني = جلسة واحدة في
    كل لحظة، فمتصفح ثانٍ ينتظر بدل أن يُرفض. القفل يتحرّر تلقائياً إن ماتت العملية."""
    import time

    deadline = time.monotonic() + timeout_s
    while True:
        for i in range(_slots()):
            fh = open(_lock_dir() / f"seat-{i}.lock", "a+")
            if _try_lock(fh):
                return fh
            fh.close()
        if time.monotonic() >= deadline:
            raise RuntimeError(f"CloakBrowser: كل الجلسات ({_slots()}) مشغولة منذ {int(timeout_s)} ث "
                               "— الترخيص المجاني يسمح بمتصفح واحد في كل لحظة")
        time.sleep(1.0)


def _release_seat(fh) -> None:
    """Idempotent: called on close() AND on the browser's «disconnected» event."""
    if fh.closed:
        return
    try:
        if sys.platform == "win32":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    except (OSError, ValueError):
        pass
    finally:
        try:
            fh.close()
        except (OSError, ValueError):
            pass


#: رسالة «حد الجلسات» (رمز خروج 76 من الملف التنفيذي) — تحوي «مشغولة» فلا يُعدّ CloakBrowser معطّلاً ويُستبدل
SESSION_LIMIT_MESSAGE = ("CloakBrowser: الجلسة الوحيدة المسموحة في الترخيص ما زالت مشغولة عند خادم الترخيص (جلسة "
                         "أُغلقت للتو أو انهارت تبقى محسوبة حتى 4 دقائق) — أعد المحاولة بعد دقائق، أو ارفع الخطة "
                         "واضبط CLOAKBROWSER_MAX_SESSIONS")


def _is_session_limit(exc: BaseException, opts: Dict[str, Any]) -> bool:
    try:
        from cloakbrowser.browser import license_error_from

        lic = license_error_from(exc, opts)
    except Exception:  # noqa: BLE001
        return False
    return lic is not None and "session limit" in str(lic).lower()


def _cloak_options(headless: bool, proxy: Optional[Dict[str, str]]) -> Dict[str, Any]:
    """خيارات إطلاق جديدة لكل محاولة (ملف رفض الترخيص فريد لكل إطلاق)."""
    from cloakbrowser import build_launch_options

    opts = build_launch_options(headless=headless, proxy=proxy)
    root = hasattr(os, "geteuid") and os.geteuid() == 0
    if not root:
        # عزل العارض يبقى مفعّلاً (المكتبة تضيف --no-sandbox افتراضياً) — نفس قاعدة المشغّل القديم
        opts["args"] = [a for a in opts["args"] if a != "--no-sandbox"]
        opts["chromium_sandbox"] = True
    if sys.platform.startswith("linux") and "--disable-dev-shm-usage" not in opts["args"]:
        opts["args"].append("--disable-dev-shm-usage")
    return opts


def _launch_cloak(p, headless: bool, proxy: Optional[Dict[str, str]]):
    import time

    from cloakbrowser import guard_browser

    seat = _acquire_seat(float(os.getenv("CLOAKBROWSER_SEAT_WAIT_SECONDS", "900")))
    # المقعد المحلي يتحرّر لحظة إغلاق المتصفح، لكن خادم الترخيص يعدّ الجلسة المغلقة/المنهارة حتى 4 دقائق فيرفض
    # الإطلاق التالي برمز 76. قيس على الإنتاج 2026-12-21: تطبيق الهوية فشل فوراً بـ«Target … has been closed». ننتظر
    # تحرّر الجلسة بدل الفشل (بالمقعد المحلي محجوزاً، فلا يسبقنا متصفح آخر من عملياتنا).
    deadline = time.monotonic() + float(os.getenv("CLOAKBROWSER_LIMIT_RETRY_SECONDS", "300"))
    while True:
        opts = _cloak_options(headless, proxy)
        try:
            browser = p.chromium.launch(**opts)
            break
        except Exception as exc:  # noqa: BLE001
            if _is_session_limit(exc, opts):
                if time.monotonic() < deadline:
                    _log.warning("CloakBrowser: حد الجلسات عند خادم الترخيص (76) — انتظار تحرّر الجلسة ثم إعادة الإطلاق")
                    time.sleep(float(os.getenv("CLOAKBROWSER_LIMIT_RETRY_INTERVAL", "20")))
                    continue
                _release_seat(seat)
                raise RuntimeError(SESSION_LIMIT_MESSAGE) from None
            _release_seat(seat)
            raise
    guard_browser(browser, opts)
    original = browser.close

    def close(*a, **kw):
        try:
            return original(*a, **kw)
        finally:
            _release_seat(seat)

    browser.close = close
    browser.on("disconnected", lambda *_: _release_seat(seat))
    _mark(browser, "")
    return browser


def chrome_channel() -> str:
    """Chrome المثبَّت افتراضياً؛ ``XSUITE_CHROME_CHANNEL=chromium`` = المتصفح المرفق."""
    channel = (os.getenv("XSUITE_CHROME_CHANNEL") or "").strip() or "chrome"
    return "" if channel.lower() == "chromium" else channel


def user_agent_for(version: str, channel: str = "chrome") -> str:
    """UA كما يرسله هذا الـChrome في الوضع المرئي (المختزل: ``Chrome/<major>.0.0.0`` ونظام
    مُجمّد) — فيطابق ``sec-ch-ua`` و``navigator.userAgentData`` اللذين لا نلمسهما."""
    major = str(version or "").split(".")[0]
    if not major.isdigit():
        return ""
    system = {"win32": "Windows NT 10.0; Win64; x64",
              "darwin": "Macintosh; Intel Mac OS X 10_15_7"}.get(sys.platform, "X11; Linux x86_64")
    ua = (f"Mozilla/5.0 ({system}) AppleWebKit/537.36 (KHTML, like Gecko) "
          f"Chrome/{major}.0.0.0 Safari/537.36")
    return ua + f" Edg/{major}.0.0.0" if (channel or "").startswith("msedge") else ua


def launch_args() -> List[str]:
    """الأعلام الوحيدة المسموحة — كلها لازمة للتشغيل، لا شيء يُضعف الأمان أو يكشف الأتمتة."""
    args: List[str] = []
    if engine() == "playwright":
        args.append("--disable-blink-features=AutomationControlled")   # Patchright يضيفها
    if sys.platform.startswith("linux"):
        args.append("--disable-dev-shm-usage")         # /dev/shm في Docker صغير فيتعطّل العارض
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            raise PermissionError("Chromium requires a non-root sandboxed user")
    return args


def _launch(p, channel: str, options: Dict[str, Any]):
    opts = dict(options, channel=channel) if channel else dict(options)
    opts["chromium_sandbox"] = True
    return p.chromium.launch(**opts)


def _version(p, channel: str, base: Dict[str, Any]) -> str:
    """نسخة المتصفح الفعلية (تُقاس مرة لكل عملية): منها يُبنى UA قبل الإطلاق الحقيقي."""
    key = (engine(), channel or "chromium")
    with _lock:
        if key not in _versions:
            probe = _launch(p, channel, {k: v for k, v in base.items() if k != "proxy"})
            try:
                _versions[key] = probe.version
            finally:
                probe.close()
        return _versions[key]


def _mark(browser, ua: str) -> None:
    try:
        browser._moj_stealth = {"engine": engine(), "user_agent": ua}
    except Exception:  # noqa: BLE001 - علامة اختيارية
        pass


def is_stealth(browser) -> bool:
    """أُطلق من ``launch()`` (فالـUA محسوم على مستوى المتصفح)؟"""
    return isinstance(getattr(browser, "_moj_stealth", None), dict)


def _launch_consistent(p, channel: str, base: Dict[str, Any], headless: bool, retry: bool = True):
    if not headless:
        browser = _launch(p, channel, base)        # UA الأصلي صحيح أصلاً
        _mark(browser, "")
        return browser
    version = _version(p, channel, base)
    ua = user_agent_for(version, channel or "chromium")
    args = base["args"] + ([f"--user-agent={ua}"] if ua else [])
    browser = _launch(p, channel, dict(base, args=args))
    if retry and browser.version.split(".")[0] != version.split(".")[0]:
        # Chrome حدّث نفسه بعد قياس نسخته: UA قديم يناقض sec-ch-ua — أعد الإطلاق بالصحيح
        with _lock:
            _versions[(engine(), channel or "chromium")] = browser.version
        browser.close()
        return _launch_consistent(p, channel, base, headless, retry=False)
    _mark(browser, ua)
    return browser


def launch(p, headless: bool = True, *, proxy: Optional[Dict[str, str]] = None):
    """أطلق Chrome بلا آثار أتمتة. ``p`` من ``sync_playwright()`` في هذه الوحدة.

    القناة المثبّتة أولاً (``chrome_channel()``) ثم Chromium المرفق احتياطياً؛ يُرفع خطأ
    يجمع سببي الفشل إن تعذّر الاثنان.
    """
    if engine() == "cloak":
        try:
            return _launch_cloak(p, headless, proxy)
        except Exception as e:  # noqa: BLE001
            from cloakbrowser.browser import license_error_from

            if "مشغولة" in str(e) or license_error_from(e, {}) is not None:
                raise                      # مقعد/ترخيص: سبب صريح لا يُخفى بمتصفح آخر
            _cloak_broken.append(str(e).splitlines()[0][:200])
            _log.error("CloakBrowser لم يعمل هنا (%s) — أكمل بـPatchright + Chrome المثبّت. على ويندوز "
                       "مع Kaspersky يُقتل الملف فوراً (0xC0E90002): استثنِ مجلد ~/.cloakbrowser", _cloak_broken[0])
            if engine() == "cloak":
                raise
            return launch(p, headless, proxy=proxy)
    base: Dict[str, Any] = {"headless": headless, "args": launch_args()}
    if proxy:
        base["proxy"] = proxy
    if engine() == "playwright":
        base["ignore_default_args"] = ["--enable-automation"]
    errors = []
    for channel in ([chrome_channel()] if chrome_channel() else []) + [""]:
        try:
            return _launch_consistent(p, channel, base, headless)
        except Exception as e:  # noqa: BLE001 - جرّب المتصفح التالي
            errors.append(f"{channel or 'chromium'}: {str(e).splitlines()[0][:200]}")
    hint = ""
    if not _driver_present(engine()):
        hint = (" — ملف تشغيل المحرّك مفقود: أعد التثبيت "
                "(pip install --force-reinstall --no-deps patchright playwright) "
                "واستثنِ مجلد venv من مضاد الفيروسات")
    raise RuntimeError("تعذّر تشغيل المتصفح — " + " | ".join(errors) + hint)


def context_options(browser, options: Dict[str, Any]) -> Dict[str, Any]:
    """خيارات سياق متّسقة مع المتصفح نفسه.

    - UA: لا شيء إن أُطلق المتصفح من ``launch()``؛ وإلا (مسار قديم/اختبار) UA بنفس نسخة
      ``sec-ch-ua`` بدل «HeadlessChrome» الذي يرد عليه X بـ403.
    - الشاشة: أكبر من نافذة العرض كما في أي جهاز حقيقي.
    """
    out = dict(options)
    if (getattr(browser, "_moj_stealth", None) or {}).get("engine") == "cloak":
        return out          # الملف التنفيذي يبلّغ UA والشاشة متّسقة أصلاً — لا نلمسها
    if not out.get("user_agent") and not is_stealth(browser):
        ua = user_agent_for(str(getattr(browser, "version", "") or ""))
        if ua:
            out["user_agent"] = ua
    if not out.get("no_viewport") and not out.get("screen"):
        vp = out.get("viewport") or {"width": 1280, "height": 720}
        w, h = int(vp.get("width") or 1280), int(vp.get("height") or 720)
        out["screen"] = next(({"width": sw, "height": sh} for sw, sh in _SCREENS
                              if sw >= w and sh >= h + 80), {"width": w, "height": h + 80})
    return out


def main_world_evaluate(target, expression: str, arg: Any = None):
    """``evaluate`` في عالم الصفحة نفسه (متغيراتها وcallbacks الكابتشا).

    Patchright يعزل ``evaluate`` افتراضياً، وPlaywright العادي يعمل في عالم الصفحة أصلاً
    ولا يعرف ``isolated_context`` — فيُفحص التوقيع لا المحرّك (صفحة الاختبار قد تكون من أيهما).
    """
    try:
        isolated = "isolated_context" in inspect.signature(target.evaluate).parameters
    except (TypeError, ValueError):
        isolated = False
    if isolated:
        return target.evaluate(expression, arg, isolated_context=False)
    return target.evaluate(expression, arg)


def goto(page, url: str, *, retries: int = 1, wait_ms: int = 2500, **kwargs):
    """``page.goto`` بإعادة واحدة على عطل شبكة عابر فقط (``TRANSIENT_NET_ERRORS``).

    قيس 2026-10-25: ``ERR_CONNECTION_CLOSED`` في قراءة الخط الزمني عبر بروكسي Oxylabs
    السعودي، ثم نجحت 4 تحميلات متتالية بنفس المسار — انقطاع نفق، لا حجب. أي خطأ آخر
    (مهلة/403/…) يُرفع كما هو: لا نُخفي فشلاً حقيقياً.
    """
    for attempt in range(retries + 1):
        try:
            return page.goto(url, **kwargs)
        except Exception as e:  # noqa: BLE001
            if attempt >= retries or not any(code in str(e) for code in TRANSIENT_NET_ERRORS):
                raise
            _log.warning("goto %s: %s — إعادة المحاولة", url, str(e).splitlines()[0][:120])
            page.wait_for_timeout(wait_ms)
