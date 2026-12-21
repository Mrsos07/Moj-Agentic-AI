# خادم MCP مدمج في النظام — المصدر الوحيد لهذا الخادم (system/mcps).
# يحمّله app/aeos/mcp/catalog.py عند الإقلاع؛ المسار القديم في app/aeos/mcp/servers اسم بديل.
"""
Playwright X MCP server.

Logs into X **using the account's saved cookies** (Playwright ``storage_state``)
and browses the authenticated home timeline, returning the tweets it sees so the
employee can decide how to engage (like / reply / retweet) according to its
persona instructions.

This is a *native* Playwright MCP server: it reuses the cookie files already
produced by the cookie-upload flow (``app/x/cookies/<label>.json``, Playwright
format including the httpOnly ``auth_token``) and the browser-launch helper from
the existing X automation. Interaction tools (like/reply/retweet) are provided by
the separate ``x`` MCP server; this server focuses on *reading* the timeline.

Tools:
    - read_timeline(limit=10, list_type="home"): authenticated timeline read.
    - read_trends(limit=10): the account's own "Trending" tab (Explore).
    - search_tweets(query, limit=10): live search results for a query/trend.
    - read_top_posts(limit=12): the Creator "Inspiration → Top Posts" page
      (top-performing posts X surfaces for this account), so the employee can
      engage with what is trending among creators in its field.
    - read_user_profile(handle, limit=30): a target user's bio + original
      tweets + replies — the raw sample used by the persona-cloning system to
      imitate that account's style, topics and discussion manner.
    - read_account_profile(handle): the account's own identity as X shows it
      now (name, bio, avatar, header) — mirrored on the employee card.
"""
from __future__ import annotations

import logging
import re
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.aeos.mcp.base import IMCPServer, MCPRequest, MCPResponse

logger = logging.getLogger("aeos.mcp.playwright_x")


@contextmanager
def _browser_slot(timeout: float):
    """احجز المتصفح بانتظار **محدود** بدل الانتظار الأبدي.

    قفل المتصفح مشترك مع دورات الموظفين، وطور الرصد وحده يحجزه دقيقة أو أكثر.
    العمليات التفاعلية (كاستنساخ حساب) كانت تنتظر القفل بلا حدّ حتى تنتهي مهلة
    الطلب، فتظهر للمستخدم رسالة «انتهت المهلة» الغامضة. الآن نفشل سريعاً برسالة
    تشرح السبب ويمكن التصرّف بناءً عليها.
    """
    from app.services.x_bridge import browser_lock

    if not browser_lock.acquire(timeout=timeout):
        raise RuntimeError(
            "المتصفح مشغول الآن بدورة موظف ذكي (تصفّح/نشر). أعد المحاولة بعد "
            "دقيقة، أو أوقف الموظف مؤقتاً لتسريع العملية."
        )
    try:
        yield
    finally:
        browser_lock.release()

# نفس مجلد الكوكيز المستخدم في رفع الكوكيز وأتمتة X
_COOKIES_DIR = Path(__file__).resolve().parents[3] / "app" / "x" / "cookies"


def _guard_captcha(page) -> None:
    """كابتشا في مسار القراءة = «لا تغريدات» كاذبة؛ نحلها أو نفشل بوضوح."""
    from app.core.captcha_browser import guard_page

    guard_page(page, log=logger.info)


def _new_context(browser, storage_state_path: str, *, viewport=None,
                 page_url: str = "https://x.com/home"):
    """سياق يجهّز Cloudflare مسبقاً إن وُجد CAPTCHA_PROXY (وإلا سياق عادي)."""
    from app.core.captcha_browser import new_context

    kwargs = {"viewport": viewport} if viewport else {}
    return new_context(browser, storage_state_path, page_url=page_url, **kwargs)


def _sync_playwright():
    """Patchright + Chrome الخفي — نفس مُطلِق وحدات X (``x_captcha``)، لا Playwright العادي."""
    from app.x.modules.x_captcha import sync_playwright

    return sync_playwright()


def _goto(page, url: str, **kwargs):
    """تنقّل بإعادة واحدة على عطل شبكة عابر (ERR_CONNECTION_CLOSED من نفق البروكسي)."""
    from app.x.modules.x_captcha import goto

    return goto(page, url, **kwargs)


def _failover(fn):
    """القراءة تُعاد مرة واحدة بIP سعودي جديد إن سقط مسار البروكسي في أول تنقّل
    (``ProxyRouteError`` من ``goto``) — كل قراءة تفتح متصفحاً جديداً فتأخذ الجلسة البديلة."""
    import functools

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        from app.x.modules.x_captcha import pool_module, with_proxy_failover

        call = with_proxy_failover(fn)
        pool = pool_module()
        if not pool.enabled():
            return call(*args, **kwargs)
        # على عامل من مجمّع المتصفحات: متصفح مُعاد استخدامه وسياق جديد لهذه القراءة وحدها
        state = kwargs.get("storage_state_path") or (args[1] if len(args) > 1 else None)
        wait = float(kwargs.get("lock_timeout") or 0) or None
        return pool.get().submit(lambda: call(*args, **kwargs), affinity=str(state) if state else None,
                                 wait=wait, busy_message=_BUSY if wait else None)

    return wrapper


_BUSY = ("المتصفح مشغول الآن بدورة موظف ذكي (تصفّح/نشر). أعد المحاولة بعد دقيقة، أو أوقف "
         "الموظف مؤقتاً لتسريع العملية.")


def _browser_guard():
    """قفل المتصفح القديم يُسلسل كل شيء في العملية — المجمّع يحدّ التزامن بنفسه، فلا قفل معه."""
    import contextlib

    from app.services.x_bridge import browser_lock
    from app.x.modules.x_captcha import pool_module

    return contextlib.nullcontext() if pool_module().enabled() else browser_lock


#: زر شاشة خطأ X («Something went wrong, but don't fret — let's give it another shot.»)
_RETRY_BUTTON = re.compile(r"^\s*(?:Try again|Retry|حاول مرة أخرى|حاول مجدداً|إعادة المحاولة|أعد المحاولة)\s*$", re.I)


def _wait_cards(page, selector: str, timeout_ms: int, retries: int = 3) -> None:
    """انتظر بطاقات المحتوى، وإن ظهرت شاشة خطأ X اضغط «Try again» بدل انتظار المهلة كاملة.

    قيس 2026-10-26: دورة كاملة بلا أي فعل لأن الخط الزمني والترندات وبحث التخصص فشلت كلها
    بـ«Locator.wait_for: Timeout 45000ms». الصفحة كانت شاشة «Something went wrong… Try again»
    (الحساب سليم: HomeTimeline أعاد 200 وحدّه 499/500)، وبعد ضغطتين ظهر المحتوى. الانتظار
    وحده لا يشفيها أبداً. يرفع الخطأ كما كان إن لم يظهر المحتوى (المستدعون يعاملونه كفشل/فراغ).
    """
    deadline = time.time() + timeout_ms / 1000.0
    loc = page.locator(selector).first
    clicks = 0
    while (remaining := deadline - time.time()) > 0:
        try:
            loc.wait_for(state="visible", timeout=int(min(4.0, max(0.5, remaining)) * 1000))
            return
        except Exception:  # noqa: BLE001 - لم يظهر بعد
            pass
        if clicks >= retries:
            continue
        try:
            btn = page.get_by_role("button", name=_RETRY_BUTTON)
            if btn.count() and btn.first.is_visible():
                btn.first.click(timeout=5_000)
                clicks += 1
                logger.info("X error screen at %s → Try again (%d/%d)", page.url, clicks, retries)
        except Exception:  # noqa: BLE001
            pass
    if clicks:
        raise TimeoutError(f"X أظهر «Something went wrong» ولم يظهر المحتوى بعد {clicks} محاولات "
                           f"«Try again» ({page.url})")
    loc.wait_for(state="visible", timeout=500)   # يرفع خطأ Playwright الأصلي


# رأس صفحة الحساب: الاسم والنبذة بمحدّدات read_user_profile المتحقَّق منها حيّاً، والصورة
# عبر رابط /<handle>/photo، والغلاف عبر /<handle>/header_photo (ولا يظهر profile_banners
# في صفحة الحساب إلا لغلافه هو). X يرسم الإيموجي <img alt> فيُسقطها innerText — قيس حيّاً:
# «صقر الجزيرة 🇸🇦» قُرئ بلا العلم — لذا يُبنى النص من العُقد مع alt الصور.
_HEADER_JS = r"""
(handle) => {
  const h = (handle || '').toLowerCase();
  const textOf = el => {
    let out = '';
    for (const n of el.childNodes) {
      if (n.nodeType === 3) out += n.textContent;
      else if (n.nodeName === 'IMG') out += n.getAttribute('alt') || '';
      else if (n.nodeName === 'BR') out += '\n';
      else if (n.nodeType === 1) out += textOf(n);
    }
    return out;
  };
  const block = document.querySelector('div[data-testid="UserName"]');
  const first = block ? block.querySelector('span') : null;
  let name = first ? textOf(first).trim() : '';
  if (!name && block) {
    name = (block.innerText || '').split('\n').map(s => s.trim()).find(s => s && !s.startsWith('@')) || '';
  }
  const bioEl = document.querySelector('div[data-testid="UserDescription"]');
  const linkImg = (suffix, pat) => {
    for (const a of document.querySelectorAll('a[href]')) {
      if ((a.getAttribute('href') || '').toLowerCase() === `/${h}/${suffix}`) {
        const img = a.querySelector(`img[src*="${pat}"]`);
        if (img && img.src) return img.src;
      }
    }
    return '';
  };
  let avatar = linkImg('photo', 'profile_images');
  if (!avatar) {
    const c = document.querySelector(`div[data-testid="UserAvatar-Container-${handle}"] img[src*="profile_images"]`);
    avatar = c ? c.src : '';
  }
  let banner = linkImg('header_photo', 'profile_banners');
  if (!banner) {
    const b = document.querySelector('img[src*="profile_banners"]');
    banner = b ? b.src : '';
  }
  return { name, bio: bioEl ? textOf(bioEl).trim() : '', avatar_url: avatar, banner_url: banner };
}
"""
_X_CDN = ("https://pbs.twimg.com/", "https://abs.twimg.com/")


def account_header(raw: Dict[str, Any]) -> Dict[str, str]:
    """رأس الحساب منظّفاً: روابط صور X فقط، بأعلى دقة يعرضها (400x400 للصورة و1500x500 للغلاف)."""
    def cdn(url: Any) -> str:
        url = str(url or "").strip()
        return url if url.startswith(_X_CDN) else ""

    return {
        "name": str(raw.get("name") or "").strip()[:60],
        "bio": str(raw.get("bio") or "").strip()[:300],
        "avatar_url": re.sub(r"_(normal|bigger|mini|x96|\d+x\d+)(\.\w+)$", r"_400x400\2",
                             cdn(raw.get("avatar_url"))),
        "banner_url": re.sub(r"/\d+x\d+$", "/1500x500", cdn(raw.get("banner_url"))),
    }


def _own_handle(page, wait_ms: int = 15_000) -> str:
    """يوزر الحساب المسجّل فعلاً من رابط «الملف الشخصي» في قائمة X الجانبية — لا من إعداداتنا.

    قيس 2026-11-08: المالك غيّر يوزر الحساب على X (nxjrjrjdj ← nxjrjrjdj2)، فصارت
    ``x.com/nxjrjrjdj`` «هذا الحساب غير موجود» وفشل جلب الهوية بانتظار رأس لا يظهر أبداً.
    """
    link = page.locator('a[data-testid="AppTabBar_Profile_Link"]').first
    try:
        link.wait_for(state="attached", timeout=wait_ms)
        return (link.get_attribute("href") or "").strip("/").split("/")[0].split("?")[0]
    except Exception:  # noqa: BLE001 - لا قائمة جانبية (تخطيط آخر): نبقى على المعروف
        return ""


def _goto_own_profile(page, handle: str) -> str:
    """افتح صفحة الحساب نفسه بيوزره **الحالي** على X وأعده (قد يختلف عن المحفوظ عندنا)."""
    _goto(page, f"https://x.com/{handle}", wait_until="domcontentloaded")
    _guard_captcha(page)
    own = _own_handle(page)
    if own and own.lower() != (handle or "").lower():
        logger.warning("X handle changed: @%s is now @%s — reading the current profile", handle, own)
        _goto(page, f"https://x.com/{own}", wait_until="domcontentloaded")
        _guard_captcha(page)
        return own
    return handle


def _profile_header(page, handle: str, wait_ms: int = 15_000) -> Dict[str, str]:
    """اقرأ رأس صفحة الحساب المفتوحة: ينتظر الاسم ثم يمهل الصورة لحظة ليُعرف رابطها."""
    _wait_cards(page, 'div[data-testid="UserName"]', wait_ms)
    try:
        page.locator('img[src*="profile_images"]').first.wait_for(state="attached", timeout=5_000)
    except Exception:  # noqa: BLE001
        pass
    return account_header(page.evaluate(_HEADER_JS, handle) or {})


# دالة JS لاستخراج بطاقة تغريدة واحدة — مشتركة بين قارئ التايم لاين وقارئ الخلايا
_ARTICLE_FN = r"""
  const readArticle = a => {
    const textEl = a.querySelector('div[data-testid="tweetText"]');
    const text = textEl ? textEl.innerText : '';
    let url = '';
    const links = a.querySelectorAll('a[href*="/status/"]');
    for (const l of links) {
      const href = l.getAttribute('href') || '';
      if (/\/status\/\d+/.test(href)) { url = l.href; break; }
    }
    let author = '', handle = '';
    const userEl = a.querySelector('div[data-testid="User-Name"]');
    if (userEl) {
      const parts = (userEl.innerText || '').split('\n').map(s => s.trim()).filter(Boolean);
      author = parts[0] || '';
      const h = parts.find(s => s.startsWith('@'));
      handle = h || '';
    }
    // استخرج صورة حقيقية من التغريدة (وسائط X الأصلية) إن وُجدت — نتجاهل
    // صور البروفايل والإيموجي، ونأخذ فقط وسائط المنشور pbs.twimg.com/media.
    let media = '';
    const photo = a.querySelector('div[data-testid="tweetPhoto"] img, img[src*="pbs.twimg.com/media"]');
    if (photo && photo.src) { media = photo.src; }
    // العدّادات والتوقيت — نفس محدّدات _MY_POSTS_JS المتحقَّق منها حيّاً. بدونها
    // لا يعرف الموظف أي تغريدة «مهمّة» (منتشرة/حديثة) فيُرتّب بالكلمات فقط.
    const timeEl = a.querySelector('time');
    const created_at = timeEl ? (timeEl.getAttribute('datetime') || '') : '';
    const group = a.querySelector('div[role="group"]');
    const group_label = group ? (group.getAttribute('aria-label') || '') : '';
    const counts_text = group ? (group.innerText || '').replace(/\n/g, ' ') : '';
    const per = {};
    for (const tid of ['reply', 'retweet', 'like']) {
      const b = a.querySelector(`button[data-testid="${tid}"], div[data-testid="${tid}"]`);
      if (b) { per[tid] = b.getAttribute('aria-label') || ''; }
    }
    const viewsLink = a.querySelector('a[href*="/analytics"]');
    if (viewsLink) { per['views'] = viewsLink.getAttribute('aria-label') || viewsLink.innerText || ''; }
    return { author, handle, text, url, media, created_at, group_label, counts_text, per_button: per };
  };
"""

# JS لاستخراج التغريدات الظاهرة على التايم لاين
_EXTRACT_JS = r"""
() => {""" + _ARTICLE_FN + r"""
  return Array.from(document.querySelectorAll('article[data-testid="tweet"]'))
    .map(readArticle).filter(t => t.url && t.text);
}
"""

# JS بمستوى الخلايا (cellInnerDiv) لتبويب الردود والبحث: الخلية بلا بطاقة فاصلُ «محادثة».
# داخل المحادثة البطاقة السابقة لردّ الحساب هي ما ردّ عليه فعلاً. أما الرد الذي أُخفي أصله
# فيحمل وسم «ردًا على @…» — وكان يُنسب له خطأً أصلٌ هو آخر بطاقة ظاهرة (غالباً ردّ آخر
# للحساب نفسه فيُعدّ «تكملة ثريد»). قيس حيّاً على @halgawi.
_CELLS_JS = r"""
() => {""" + _ARTICLE_FN + r"""
  const LABEL = /^(ردًا على|رداً على|ردا على|Replying to)/;
  return Array.from(document.querySelectorAll('div[data-testid="cellInnerDiv"]')).map(c => {
    const a = c.querySelector('article[data-testid="tweet"]');
    if (!a) { return { sep: true }; }
    const t = readArticle(a);
    const lines = (a.innerText || '').split('\n').map(s => s.trim()).filter(Boolean);
    const li = lines.findIndex(l => LABEL.test(l));
    t.reply_to = [];
    if (li >= 0 && li < 8) {
      for (const l of lines.slice(li, li + 4)) {
        const m = l.match(/@\w{1,30}/g);
        if (m) { t.reply_to.push(...m); }
      }
      if (!t.reply_to.length) { t.reply_to.push('?'); }
    }
    return t;
  }).filter(t => t.sep || (t.url && t.text));
}
"""


def pair_cells(cells: List[Dict[str, Any]], target: str, pairing: bool = True) -> Dict[str, List[Dict[str, Any]]]:
    """صنّف بطاقات الحساب الهدف في لقطة خلايا واحدة إلى ردود (بسياقها أو بلا سياق) وأصلية.

    ``pairing=False`` لنتائج البحث: كل بطاقة مستقلة هناك، فالسابقة ليست أصلاً للرد.
    ``target`` بصيغة ``@handle`` بأحرف صغيرة.
    """
    out: Dict[str, List[Dict[str, Any]]] = {"pairs": [], "loose": [], "originals": []}
    prev: Optional[Dict[str, Any]] = None
    for c in cells:
        if c.get("sep"):
            prev = None
            continue
        own = (c.get("handle") or "").lower() == target
        if own:
            item = {k: v for k, v in c.items() if k != "reply_to"}
            if c.get("reply_to"):
                item["replying_to"] = [h for h in c["reply_to"] if h != "?"]
                out["loose"].append(item)
            elif pairing and prev is not None and prev.get("text"):
                item["in_reply_to"] = {
                    "handle": prev.get("handle", ""),
                    "text": (prev.get("text") or "")[:400],
                    "self": (prev.get("handle") or "").lower() == target,
                }
                out["pairs"].append(item)
            else:
                out["originals"].append(item)
        prev = c if pairing else None
    return out

# JS لاستخراج الترندات من تبويب Explore/Trending
# بطاقة الترند تحوي عادةً: رقم ترتيب + سطر تصنيف («Trending in …»/«رائج») +
# اسم الترند + عدد المنشورات، مع أسطر فاصلة تحمل النقطة «·» فقط. الكود يتخطّى
# الفواصل («·») ورقم الترتيب وعدد المنشورات وسطر التصنيف، ويشترط أن يحوي الاسم
# حرفاً/وسماً فعلياً (لا رموزاً)، ويتجاهل البطاقات المموّلة/الإعلانية.
_TRENDS_JS = r"""
() => {
  // طبّع: أبدل النقاط الفاصلة (·/•) بمسافة واطوِ المسافات
  const norm = s => (s || '').replace(/[·•\u00B7\u2022]/g, ' ').replace(/\s+/g, ' ').trim();
  // سطر فاصل: لا يحوي أي حرف/رقم/وسم (رموز فقط) — يُتخطّى
  const isSep = p => !/[\p{L}\p{N}#@]/u.test(p || '');
  // يحوي حرفاً أو وسماً/منشناً (اسم ترند فعلي)
  const hasWord = p => /[\p{L}#@]/u.test(p || '');
  // رقم ترتيب قصير (1..999) لاتيني/عربي
  const isRank = p => /^[\d\u0660-\u0669]{1,3}$/.test((p || '').replace(/[.,\s]/g, ''));
  // سطر عدد المنشورات: رقم + كلمة منشورات/تغريدات (أو اختصار)
  const isPosts = p => /\d/.test(p) && /(posts?|منشور|تغريد|ألف|آلاف|مليون|\bK\b|\bM\b)/i.test(p);
  // سطر تصنيف: رائج/Trending/يتداول/المتداول/LIVE — بلا اعتماد على «في/in» المجرّدة.
  // «المتداول في المملكة العربية السعودية» = ترويسة القسم (Trending in Saudi Arabia).
  // ملاحظة: نطابق «متداول» مجرّدةً (لا «المتداول» فقط) — بطاقة مثل
  // «الاقتصاد و الأعمال متداول» هي ترويسة قسم، وكانت تُقرأ كاسم ترند فتصبح
  // «موضوعاً» للمنشور بلا أي مضمون حقيقي.
  const isCategory = p => /(trending|رائج|الرائج|يتداول|متداوَل|متداول|الأكثر\s*تداول|\bLIVE\b|مباشر|trending\s*in|الترند\s*في)/i.test(p) && !/\d{3,}/.test(p);
  // بطاقة مموّلة/إعلانية — تُتجاهل بالكامل
  const isPromoted = t => /(Promoted|مُموّل|مموّل|ممول|إعلان|\bAd\b)/i.test(t || '');
  const out = [];
  document.querySelectorAll('[data-testid="trend"]').forEach(e => {
    const full = e.innerText || '';
    if (isPromoted(full)) { return; }
    const parts = full.split('\n').map(norm).filter(Boolean);
    let name = '', category = '', posts = '';
    for (const p of parts) {
      if (isSep(p)) { continue; }
      if (isRank(p)) { continue; }
      if (isPosts(p)) { if (!posts) posts = p; continue; }
      if (isCategory(p)) { if (!category) category = p; continue; }
      if (!name && hasWord(p)) { name = p; }
    }
    if (name && hasWord(name) && !isRank(name)) { out.push({ name, category, posts }); }
  });
  return out;
}
"""


# JS لاستخراج منشورات الحساب نفسه مع مؤشرات أدائها (ردود/إعادات/إعجابات/مشاهدات).
# X يضع العدّادات داخل ``div[role="group"]`` مع aria-label وصفي، كما يظهرها نصّاً
# بجانب كل أيقونة. نُعيد الاثنين خاماً ونحلّلهما في بايثون (أرقام عربية/K/M/ألف).
_MY_POSTS_JS = r"""
() => {
  const arts = Array.from(document.querySelectorAll('article[data-testid="tweet"]'));
  return arts.map(a => {
    const textEl = a.querySelector('div[data-testid="tweetText"]');
    const text = textEl ? textEl.innerText : '';
    let url = '';
    for (const l of a.querySelectorAll('a[href*="/status/"]')) {
      const href = l.getAttribute('href') || '';
      if (/\/status\/\d+/.test(href)) { url = l.href; break; }
    }
    let handle = '';
    const userEl = a.querySelector('div[data-testid="User-Name"]');
    if (userEl) {
      const parts = (userEl.innerText || '').split('\n').map(s => s.trim()).filter(Boolean);
      handle = parts.find(s => s.startsWith('@')) || '';
    }
    const timeEl = a.querySelector('time');
    const created_at = timeEl ? (timeEl.getAttribute('datetime') || '') : '';
    const group = a.querySelector('div[role="group"]');
    const group_label = group ? (group.getAttribute('aria-label') || '') : '';
    const counts_text = group ? (group.innerText || '').replace(/\n/g, ' ') : '';
    // aria-label لكل زر على حدة (فولباك دقيق لو غاب وصف المجموعة)
    const per = {};
    for (const tid of ['reply', 'retweet', 'like']) {
      const b = a.querySelector(`button[data-testid="${tid}"], div[data-testid="${tid}"]`);
      if (b) { per[tid] = b.getAttribute('aria-label') || ''; }
    }
    const viewsLink = a.querySelector('a[href*="/analytics"]');
    if (viewsLink) { per['views'] = viewsLink.getAttribute('aria-label') || viewsLink.innerText || ''; }
    const photo = a.querySelector('div[data-testid="tweetPhoto"] img, img[src*="pbs.twimg.com/media"]');
    return {
      handle, text, url, created_at, group_label, counts_text,
      per_button: per, has_media: !!photo,
      is_pinned: /(Pinned|مثبّت|مثبت)/i.test(a.innerText || ''),
    };
  }).filter(t => t.url);
}
"""

#: كلمات العدّادات في واجهة X (عربي/إنجليزي) → المفتاح الموحّد
_METRIC_WORDS = {
    "replies": "replies", "reply": "replies", "رد": "replies", "ردود": "replies",
    "ردًا": "replies", "ردا": "replies",
    "reposts": "reposts", "repost": "reposts", "retweets": "reposts",
    "retweet": "reposts", "إعادة": "reposts", "إعادات": "reposts",
    "تدوين": "reposts", "منشور": "reposts",
    "likes": "likes", "like": "likes", "إعجاب": "likes", "إعجابات": "likes",
    "views": "views", "view": "views", "مشاهدة": "views", "مشاهدات": "views",
    "bookmarks": "bookmarks", "bookmark": "bookmarks", "إشارة": "bookmarks",
    "إشارات": "bookmarks",
}


def _to_int(raw: str) -> int:
    """حوّل «1.2K» / «٣٤» / «12 ألف» / «1,203» إلى عدد صحيح."""
    s = (raw or "").strip()
    if not s:
        return 0
    # أرقام عربية-هندية → لاتينية
    s = s.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    s = s.replace(",", "").replace("،", "").replace("\u200f", "").strip()
    mult = 1.0
    low = s.lower()
    for suffix, factor in (("k", 1_000), ("m", 1_000_000), ("ألف", 1_000),
                           ("آلاف", 1_000), ("مليون", 1_000_000)):
        if low.endswith(suffix):
            mult = factor
            s = s[: -len(suffix)].strip()
            break
    try:
        return int(float(s) * mult)
    except (TypeError, ValueError):
        return 0


def _parse_metrics(item: Dict[str, Any]) -> Dict[str, int]:
    """استخرج العدّادات من وصف مجموعة الأزرار ثم من كل زر على حدة."""
    import re

    out: Dict[str, int] = {}

    def _scan(text: str) -> None:
        # أنماط «12 likes» و «12 إعجاب» و «إعجاب 12»
        for num, word in re.findall(r"([\d٠-٩][\d٠-٩.,]*\s*(?:K|M|ألف|آلاف|مليون)?)\s*([^\W\d_]+)",
                                    text or "", re.UNICODE):
            key = _METRIC_WORDS.get(word.strip().lower())
            if key and key not in out:
                out[key] = _to_int(num)
        for word, num in re.findall(r"([^\W\d_]+)\s*([\d٠-٩][\d٠-٩.,]*\s*(?:K|M|ألف|آلاف|مليون)?)",
                                    text or "", re.UNICODE):
            key = _METRIC_WORDS.get(word.strip().lower())
            if key and key not in out:
                out[key] = _to_int(num)

    _scan(item.get("group_label") or "")
    for label in (item.get("per_button") or {}).values():
        _scan(label or "")
    _scan(item.get("counts_text") or "")
    for key in ("replies", "reposts", "likes", "views", "bookmarks"):
        out.setdefault(key, 0)
    return out


def _with_metrics(item: Dict[str, Any]) -> Dict[str, Any]:
    """حوّل الحقول الخام (aria-label/نص العدّادات) إلى أرقام وأزلها من العنصر."""
    t = dict(item)
    raw = {k: t.pop(k, None) for k in ("group_label", "counts_text", "per_button")}
    if any(raw.values()):
        t.update(_parse_metrics(raw))
    return t


# ─────────────────────── read_tweet: منشور واحد بسياقه ووسائطه ───────────────────────
# X يحمّل صفحة التغريدة من استجابة GraphQL «TweetDetail». قراءتها (لا الـDOM) تعطي النص الكامل والعدّادات
# والمنشور الأب والردود، وروابط mp4 الفعلية للفيديو (video_info.variants) — الـDOM لا يعرض إلا blob:.
_STATUS_ID = re.compile(r"/status(?:es)?/(\d+)")
#: أقصى معدّل بت لنسخة الفيديو المختارة (حجم معقول للتحليل: لقطات + كلام لا جودة عرض)
_VIDEO_MAX_BITRATE = 1_000_000


def _tweet_results(obj):
    """كل كائنات التغريدات (rest_id + legacy.full_text) أينما كانت في الاستجابة — يتحمّل تغيّر بنية X."""
    if isinstance(obj, dict):
        if obj.get("__typename") == "TweetWithVisibilityResults" and isinstance(obj.get("tweet"), dict):
            yield from _tweet_results(obj["tweet"])
            return
        if obj.get("rest_id") and isinstance(obj.get("legacy"), dict) and "full_text" in obj["legacy"]:
            yield obj
        for v in obj.values():
            yield from _tweet_results(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _tweet_results(v)


def _best_video(info: Dict[str, Any]) -> str:
    mp4 = [v for v in (info or {}).get("variants") or []
           if v.get("content_type") == "video/mp4" and v.get("url")]
    if not mp4:
        return ""
    fit = [v for v in mp4 if int(v.get("bitrate") or 0) <= _VIDEO_MAX_BITRATE]
    pick = max(fit, key=lambda v: int(v.get("bitrate") or 0)) if fit else min(mp4, key=lambda v: int(v.get("bitrate") or 0))
    return pick["url"]


def tweet_from_result(r: Dict[str, Any]) -> Dict[str, Any]:
    leg = r.get("legacy") or {}
    user = (((r.get("core") or {}).get("user_results") or {}).get("result") or {})
    handle = ((user.get("core") or {}).get("screen_name") or (user.get("legacy") or {}).get("screen_name") or "")
    name = ((user.get("core") or {}).get("name") or (user.get("legacy") or {}).get("name") or "")
    note = (((r.get("note_tweet") or {}).get("note_tweet_results") or {}).get("result") or {}).get("text")
    media = []
    for m in ((leg.get("extended_entities") or {}).get("media") or (leg.get("entities") or {}).get("media") or []):
        kind = m.get("type") or "photo"
        if kind == "photo":
            media.append({"type": "photo", "url": m.get("media_url_https") or ""})
        else:
            info = m.get("video_info") or {}
            media.append({"type": kind, "url": _best_video(info), "preview_url": m.get("media_url_https") or "",
                          "duration_ms": info.get("duration_millis")})
    urls = [u.get("expanded_url") for u in (leg.get("entities") or {}).get("urls") or [] if u.get("expanded_url")]
    quoted = (r.get("quoted_status_result") or {}).get("result")
    quoted = next(_tweet_results(quoted), None) if quoted else None
    rid = str(r.get("rest_id"))
    return {
        "id": rid, "url": f"https://x.com/{handle or 'i'}/status/{rid}", "handle": f"@{handle}" if handle else "",
        "author": name, "text": note or leg.get("full_text") or "", "created_at": leg.get("created_at") or "",
        "likes": int(leg.get("favorite_count") or 0), "reposts": int(leg.get("retweet_count") or 0),
        "replies": int(leg.get("reply_count") or 0), "quotes": int(leg.get("quote_count") or 0),
        "views": int(((r.get("views") or {}).get("count")) or 0) or None, "lang": leg.get("lang") or "",
        "media": media, "urls": urls, "in_reply_to_id": str(leg.get("in_reply_to_status_id_str") or ""),
        "quoted": tweet_from_result(quoted) if quoted else None,
    }


def parse_tweet_detail(payloads: List[Any], focal_id: str, replies_limit: int = 10) -> Dict[str, Any]:
    """الاستجابات الخام ← {tweet, parent, replies, thread}. دالة نقية (تُختبر بلا متصفح)."""
    seen: Dict[str, Dict[str, Any]] = {}
    for p in payloads:
        for r in _tweet_results(p):
            seen.setdefault(str(r["rest_id"]), r)
    focal = seen.get(str(focal_id))
    if not focal:
        return {"tweet": None, "parent": None, "replies": [], "thread": []}
    tweet = tweet_from_result(focal)
    parent = seen.get(tweet["in_reply_to_id"]) if tweet["in_reply_to_id"] else None
    others = [tweet_from_result(r) for k, r in seen.items() if k != str(focal_id)
              and (not tweet["quoted"] or k != tweet["quoted"]["id"])]
    replies = [t for t in others if t["in_reply_to_id"] == tweet["id"]]
    thread = [t for t in others if t not in replies and (not parent or t["id"] != str(parent["rest_id"]))]
    return {"tweet": tweet, "parent": tweet_from_result(parent) if parent else None,
            "replies": replies[:replies_limit], "thread": thread[:10]}


# ─────────────────────── check_session: هل جلسة الكوكيز صالحة؟ ───────────────────────
_SUSPENDED_MARKERS = ("account is suspended", "حسابك معلّق", "تم تعليق حسابك", "your account is suspended")
_LOCKED_MARKERS = ("/account/access", "your account has been locked", "تم قفل حسابك", "قفل حسابك مؤقتاً")


def classify_session(url: str, own_handle: str, body_text: str = "") -> Dict[str, Any]:
    """حالة الجلسة من صفحة X بعد فتح /home بالكوكيز — دالة نقية (تُختبر بلا متصفح).

    ok: الدخول قائم (رابط «الملف الشخصي» في القائمة الجانبية) · logged_out: تحويل لصفحة الدخول/البداية
    (الكوكيز منتهية أو أُلغيت) · locked: X قفل الحساب ويطلب تحققاً · suspended: الحساب معلّق · unknown."""
    u = (url or "").lower()
    text = (body_text or "").lower()
    if any(m in u or m in text for m in _LOCKED_MARKERS):
        return {"state": "locked", "logged_in": False, "handle": own_handle or ""}
    if any(m in text for m in _SUSPENDED_MARKERS):
        return {"state": "suspended", "logged_in": bool(own_handle), "handle": own_handle or ""}
    if own_handle:
        return {"state": "ok", "logged_in": True, "handle": own_handle}
    if "/i/flow/login" in u or "/login" in u or "/i/flow/signup" in u or re.search(r"https://(x|twitter)\.com/?(\?|$)", u):
        return {"state": "logged_out", "logged_in": False, "handle": ""}
    return {"state": "unknown", "logged_in": False, "handle": ""}


def _in_api_only_process() -> bool:
    """حاوية الـAPI في الإنتاج المفصول بلا حجم الكوكيز ولا متصفح (هما في browser/worker). قيس 2026-12-16:
    «تعذّر جلب هوية @… من X: no cookies found» من زر تحديث الهوية في البطاقة رغم أن الكوكيز سليمة."""
    try:
        from app.aeos.services.x_session import remote

        return remote()
    except Exception:  # noqa: BLE001
        return False


def _forward(request: MCPRequest, tool: str, label: str) -> MCPResponse:
    """نفّذ القراءة في خدمة المتصفح (X Suite، توكن داخلي) — بوابة الأمان فحصت الطلب هنا قبل الوصول لهذه الدالة."""
    from app.services import x_bridge

    r = x_bridge._api_call("POST", "/api/mcp/playwright_x", timeout=660, json={
        "tool": tool, "params": request.params, "cookie_label": label, "employee_id": request.employee_id})
    if r.get("success"):
        return MCPResponse.ok(**(r.get("data") or {}))
    return MCPResponse.fail(str(r.get("error") or r.get("message") or f"{tool} failed in browser service"))


class PlaywrightXMCP(IMCPServer):
    """Authenticated (cookie-based) X timeline reader via Playwright."""

    name = "playwright_x"

    _TOOLS = ["read_timeline", "read_trends", "search_tweets", "read_top_posts",
              "read_notifications", "read_user_profile", "read_my_posts",
              "read_account_profile", "read_tweet", "check_session"]

    #: Mentions tab — the replies/mentions directed at THIS account
    _MENTIONS_URL = "https://x.com/notifications/mentions"

    #: Creator inspiration "Top Posts" page (top-performing posts for this account)
    _TOP_POSTS_URL = "https://x.com/i/jf/creators/inspiration/top_posts"

    @property
    def tools(self) -> List[str]:
        return list(self._TOOLS)

    def health(self) -> bool:
        try:
            import playwright  # noqa: F401
            return _COOKIES_DIR.exists()
        except Exception:  # noqa: BLE001
            return False

    def _cookie_file(self, label: str) -> Path:
        try:
            from app.x.modules.utils import safe_label
            name = safe_label(label)
        except Exception:  # noqa: BLE001
            name = (label or "").strip()
        return _COOKIES_DIR / f"{name}.json"

    def call(self, request: MCPRequest) -> MCPResponse:
        tool = request.tool
        p = request.params
        label = request.context.get("cookie_label") or p.get("cookie_label", "")

        if tool not in self._TOOLS:
            return MCPResponse.fail(f"unknown playwright_x tool '{tool}'")
        if _in_api_only_process():
            return _forward(request, tool, label)

        cookie_file = self._cookie_file(label)
        if not cookie_file.exists():
            return MCPResponse.fail(
                f"no cookies found for account '{label}' at {cookie_file.name} — upload cookies first"
            )

        limit = int(p.get("limit", 10))
        headless = bool(p.get("headless", True))

        try:
            if tool == "read_trends":
                trends = self._read_trends(str(cookie_file), limit=limit, headless=headless)
                return MCPResponse.ok(trends=trends, count=len(trends), account=label)

            if tool == "read_top_posts":
                tweets = self._read_top_posts(str(cookie_file), limit=limit, headless=headless)
                return MCPResponse.ok(tweets=tweets, count=len(tweets), account=label)

            if tool == "read_notifications":
                # Read the Mentions tab (replies/mentions to this account). Soft
                # wait: an account with zero mentions returns [] instead of
                # failing the whole cycle.
                tweets = self._read(
                    str(cookie_file), self._MENTIONS_URL,
                    limit=limit, headless=headless, soft=True,
                )
                return MCPResponse.ok(tweets=tweets, count=len(tweets), account=label)

            if tool == "read_my_posts":
                handle = (p.get("handle") or label or "").strip().lstrip("@")
                if not handle:
                    return MCPResponse.fail("handle is required for read_my_posts")
                header: Dict[str, str] = {}
                posts = self._read_my_posts(
                    str(cookie_file), handle, limit=limit, headless=headless, header_out=header,
                )
                return MCPResponse.ok(posts=posts, count=len(posts), account=label,
                                      handle=f"@{handle}", profile=header)

            if tool == "read_account_profile":
                handle = (p.get("handle") or label or "").strip().lstrip("@")
                if not handle:
                    return MCPResponse.fail("handle is required for read_account_profile")
                profile = self._read_account_profile(
                    str(cookie_file), handle, headless=headless,
                    lock_timeout=float(p.get("lock_timeout") or 0),
                )
                return MCPResponse.ok(account=label, handle=f"@{handle}", profile=profile)

            if tool == "read_user_profile":
                handle = (p.get("handle") or "").strip().lstrip("@")
                if not handle:
                    return MCPResponse.fail("handle is required for read_user_profile")
                profile = self._read_user_profile(
                    str(cookie_file), handle, limit=limit, headless=headless,
                    lock_timeout=float(p.get("lock_timeout", 45.0)),
                    tab_budget_seconds=float(p.get("tab_budget_seconds", 18.0)),
                    replies_limit=int(p.get("replies_limit", 0) or 0),
                    replies_budget_seconds=float(p.get("replies_budget_seconds", 0) or 0),
                    history_windows=p.get("history_windows") or [],
                    history_budget_seconds=float(p.get("history_budget_seconds", 10.0)),
                    history_per_window=int(p.get("history_per_window", 40)),
                    include_replies=bool(p.get("include_replies", True)),
                )
                return MCPResponse.ok(account=label, **profile)

            if tool == "check_session":
                out = self._check_session(str(cookie_file), headless=headless,
                                          lock_timeout=float(p.get("lock_timeout") or 0))
                return MCPResponse.ok(account=label, **out)

            if tool == "read_tweet":
                url = (p.get("url") or "").strip()
                m = _STATUS_ID.search(url)
                if not m or not re.match(r"^https://(x|twitter)\.com/", url):
                    return MCPResponse.fail("url must be an x.com status link")
                out = self._read_tweet(str(cookie_file), url, m.group(1), headless=headless,
                                       replies_limit=int(p.get("replies_limit", 10) or 10))
                if not out.get("tweet"):
                    return MCPResponse.fail("tweet not found or not visible to this account")
                return MCPResponse.ok(account=label, **out)

            if tool == "search_tweets":
                query = (p.get("query") or "").strip()
                if not query:
                    return MCPResponse.fail("query is required for search_tweets")
                from urllib.parse import quote
                mode = p.get("mode", "top")  # top|live
                url = f"https://x.com/search?q={quote(query)}&src=trend_click"
                if mode == "live":
                    url += "&f=live"
                tweets = self._read(str(cookie_file), url, limit=limit, headless=headless)
                return MCPResponse.ok(tweets=tweets, count=len(tweets), account=label, query=query)

            # read_timeline
            list_type = p.get("list_type", "home")
            url = "https://x.com/home" if list_type == "home" else "https://x.com/notifications"
            tweets = self._read(str(cookie_file), url, limit=limit, headless=headless)
            return MCPResponse.ok(tweets=tweets, count=len(tweets), account=label)
        except Exception as exc:  # noqa: BLE001
            logger.exception("%s failed for %s", tool, label)
            return MCPResponse.fail(f"{tool} failed: {exc}")

    # -- Playwright work (sync API, runs in a worker thread) --------------
    @_failover
    def _read(self, storage_state_path: str, url: str, limit: int, headless: bool,
              soft: bool = False) -> List[Dict[str, Any]]:
        from app.x.modules.x_actions import _launch_browser  # reuse chrome-channel launch

        seen: Dict[str, Dict[str, Any]] = {}
        # serialize with all other browser automation: sync playwright is not
        # safe to run concurrently across threads and would deadlock the fleet.
        with _browser_guard(), _sync_playwright() as pw:
            browser = _launch_browser(pw, headless=headless)
            context = _new_context(browser, storage_state_path,
                                   viewport={"width": 1280, "height": 900})
            page = context.new_page()
            page.set_default_timeout(60_000)
            try:
                _goto(page, url, wait_until="domcontentloaded")
                _guard_captcha(page)
                # انتظر ظهور أول تغريدة (يؤكد نجاح الدخول بالكوكيز). في الوضع
                # الليّن (soft) لا نفشل الدورة إن لم توجد تغريدات (مثلاً لا توجد
                # منشنات) بل نرجع قائمة فارغة.
                try:
                    _wait_cards(page, 'article[data-testid="tweet"]', 20_000 if soft else 45_000)
                except Exception:  # noqa: BLE001
                    if soft:
                        logger.info("no tweet cards at %s (soft read -> empty)", url)
                        return []
                    raise
                # مرّر لتحميل المزيد حتى نبلغ الحد المطلوب
                for _ in range(8):
                    try:
                        batch = page.evaluate(_EXTRACT_JS) or []
                    except Exception:  # noqa: BLE001
                        batch = []
                    for t in batch:
                        u = t.get("url")
                        if u and u not in seen:
                            seen[u] = _with_metrics(t)
                    if len(seen) >= limit:
                        break
                    page.mouse.wheel(0, 2400)
                    page.wait_for_timeout(1500)
            finally:
                context.close()
                browser.close()

        return list(seen.values())[:limit]

    @_failover
    def _check_session(self, storage_state_path: str, headless: bool, lock_timeout: float = 0.0) -> Dict[str, Any]:
        """افتح /home بكوكيز الحساب: هل الدخول قائم؟ قراءة فقط — لا تفاعل ولا تغيير على الحساب."""
        from app.x.modules.x_actions import _launch_browser
        from app.x.modules.x_captcha import pool_module

        pooled = pool_module().enabled()
        slot = _browser_slot(lock_timeout) if lock_timeout > 0 and not pooled else _browser_guard()
        with slot, _sync_playwright() as pw:
            browser = _launch_browser(pw, headless=headless)
            context = _new_context(browser, storage_state_path, viewport={"width": 1280, "height": 900})
            page = context.new_page()
            page.set_default_timeout(30_000)
            try:
                _goto(page, "https://x.com/home", wait_until="domcontentloaded")
                _guard_captcha(page)
                own = _own_handle(page, wait_ms=15_000)
                try:
                    body = page.locator("body").inner_text(timeout=3_000)[:4000]
                except Exception:  # noqa: BLE001
                    body = ""
                return {**classify_session(page.url, own, body), "url": page.url.split("?")[0]}
            finally:
                context.close()
                browser.close()

    @_failover
    def _read_tweet(self, storage_state_path: str, url: str, focal_id: str, headless: bool,
                    replies_limit: int = 10) -> Dict[str, Any]:
        """منشور واحد بحساب الموظف: استجابات TweetDetail (نص كامل، أب، ردود، روابط فيديو mp4)،
        وإن لم تُلتقط فبطاقات الصفحة نفسها (بلا فيديو)."""
        from app.x.modules.x_actions import _launch_browser

        payloads: List[Any] = []

        def on_response(resp):
            if "TweetDetail" in resp.url and resp.status == 200:
                try:
                    payloads.append(resp.json())
                except Exception:  # noqa: BLE001 - استجابة غير JSON: تُتجاهل
                    pass

        with _browser_guard(), _sync_playwright() as pw:
            browser = _launch_browser(pw, headless=headless)
            context = _new_context(browser, storage_state_path, viewport={"width": 1280, "height": 900})
            page = context.new_page()
            page.set_default_timeout(60_000)
            page.on("response", on_response)
            try:
                _goto(page, url, wait_until="domcontentloaded")
                _guard_captcha(page)
                _wait_cards(page, 'article[data-testid="tweet"]', 30_000)
                page.wait_for_timeout(1500)
                if replies_limit:
                    page.mouse.wheel(0, 2400)
                    page.wait_for_timeout(1500)
                out = parse_tweet_detail(payloads, focal_id, replies_limit)
                if not out["tweet"]:
                    cards = [_with_metrics(c) for c in (page.evaluate(_CELLS_JS) or []) if not c.get("sep")]
                    idx = next((i for i, c in enumerate(cards) if _STATUS_ID.search(c.get("url") or "")
                                and _STATUS_ID.search(c["url"]).group(1) == focal_id), None)
                    if idx is not None:
                        main = {k: v for k, v in cards[idx].items() if k != "reply_to"}
                        main["media"] = [{"type": "photo", "url": main["media"]}] if main.get("media") else []
                        main["id"] = focal_id
                        parent = cards[idx - 1] if idx > 0 and cards[idx].get("reply_to") else None
                        out = {"tweet": main, "parent": parent, "replies": cards[idx + 1: idx + 1 + replies_limit],
                               "thread": [], "source": "dom"}
                out.setdefault("source", "graphql")
            finally:
                context.close()
                browser.close()
        return out

    @_failover
    def _read_top_posts(self, storage_state_path: str, limit: int, headless: bool) -> List[Dict[str, Any]]:
        """Read the Creator "Inspiration → Top Posts" page.

        The page renders standard tweet ``article`` cards, so we reuse the same
        extraction JS. It is tolerant: if the page needs a professional/creator
        account or doesn't surface posts, it returns an empty list instead of
        failing the whole cycle.
        """
        from app.x.modules.x_actions import _launch_browser

        seen: Dict[str, Dict[str, Any]] = {}
        with _browser_guard(), _sync_playwright() as pw:
            browser = _launch_browser(pw, headless=headless)
            context = _new_context(browser, storage_state_path,
                                   viewport={"width": 1280, "height": 900})
            page = context.new_page()
            page.set_default_timeout(60_000)
            try:
                _goto(page, self._TOP_POSTS_URL, wait_until="domcontentloaded")
                _guard_captcha(page)
                # انتظار ليّن: إن لم تظهر بطاقات تغريدات خلال 20 ثانية نرجع فارغاً
                try:
                    _wait_cards(page, 'article[data-testid="tweet"]', 20_000)
                except Exception:  # noqa: BLE001
                    logger.info("top_posts page has no tweet cards (account may lack creator tools)")
                    return []
                for _ in range(6):
                    try:
                        batch = page.evaluate(_EXTRACT_JS) or []
                    except Exception:  # noqa: BLE001
                        batch = []
                    for t in batch:
                        u = t.get("url")
                        if u and u not in seen:
                            seen[u] = _with_metrics(t)
                    if len(seen) >= limit:
                        break
                    page.mouse.wheel(0, 2400)
                    page.wait_for_timeout(1500)
            finally:
                context.close()
                browser.close()

        return list(seen.values())[:limit]

    @_failover
    def _read_my_posts(self, storage_state_path: str, handle: str,
                       limit: int, headless: bool,
                       header_out: Optional[Dict[str, str]] = None) -> List[Dict[str, Any]]:
        """اقرأ منشورات الحساب نفسه مع مؤشرات أدائها الفعلية.

        هذه هي حلقة التغذية الراجعة التي كانت مفقودة تماماً: بدونها لا يعرف
        الموظف أيّ منشور نجح فعلاً. نقرأ صفحته الشخصية ونستخرج لكل منشور
        (ردود/إعادات نشر/إعجابات/مشاهدات) + وقت النشر، ثم يحسب المستوى الأعلى
        معدّل التفاعل ويتعلّم منه.

        ``header_out``: يُملأ برأس الصفحة نفسها (اسم/نبذة/صورة/هيدر) بلا تنقّل إضافي —
        فتبقى بطاقة الموظف مطابقة لهويته على X مع كل قراءة أداء. فشله لا يمس القراءة.
        """
        from app.x.modules.x_actions import _launch_browser

        from app.aeos.employee.strategy import engagement_score

        target = f"@{handle.lower()}"
        seen: Dict[str, Dict[str, Any]] = {}
        with _browser_guard(), _sync_playwright() as pw:
            browser = _launch_browser(pw, headless=headless)
            context = _new_context(browser, storage_state_path,
                                   viewport={"width": 1280, "height": 1000})
            page = context.new_page()
            page.set_default_timeout(60_000)
            try:
                # يوزر الحساب الحالي على X (قد يكون تغيّر): منه تُقاس «منشوراتي» لا من المحفوظ
                handle = _goto_own_profile(page, handle)
                target = f"@{handle.lower()}"
                if header_out is not None:
                    header_out["handle"] = handle
                    try:
                        header_out.update(_profile_header(page, handle))
                    except Exception:  # noqa: BLE001
                        logger.info("profile header not read for @%s", handle)
                try:
                    _wait_cards(page, 'article[data-testid="tweet"]', 25_000)
                except Exception:  # noqa: BLE001
                    logger.info("no posts on profile of @%s", handle)
                    return []
                for _ in range(8):
                    try:
                        batch = page.evaluate(_MY_POSTS_JS) or []
                    except Exception:  # noqa: BLE001
                        batch = []
                    for item in batch:
                        url = item.get("url") or ""
                        # منشورات الحساب نفسه فقط (لا إعادات نشر لغيره)
                        if not url or f"/{handle.lower()}/status/" not in url.lower():
                            continue
                        if (item.get("handle") or "").lower() not in ("", target):
                            continue
                        if url in seen:
                            continue
                        metrics = _parse_metrics(item)
                        seen[url] = {
                            "url": url,
                            "text": (item.get("text") or "").strip(),
                            "created_at": item.get("created_at") or "",
                            "has_media": bool(item.get("has_media")),
                            "is_pinned": bool(item.get("is_pinned")),
                            **metrics,
                            "engagement": engagement_score(metrics),
                        }
                    if len(seen) >= limit:
                        break
                    page.mouse.wheel(0, 2400)
                    page.wait_for_timeout(1400)
            finally:
                context.close()
                browser.close()

        return list(seen.values())[:limit]

    @_failover
    def _read_account_profile(self, storage_state_path: str, handle: str, headless: bool,
                              lock_timeout: float = 0.0) -> Dict[str, str]:
        """هوية الحساب كما تظهر على X الآن (اسم/نبذة/صورة/هيدر) — لبطاقة الموظف.

        ``lock_timeout`` > 0 لطلب تفاعلي من المالك: يفشل سريعاً برسالة واضحة إن كان
        المتصفح محجوزاً بدورة، بدل انتظار مفتوح حتى تنتهي مهلة الطلب."""
        from app.x.modules.x_actions import _launch_browser

        from app.x.modules.x_captcha import pool_module

        pooled = pool_module().enabled()   # المجمّع يطبّق lock_timeout على انتظار العامل
        slot = _browser_slot(lock_timeout) if lock_timeout > 0 and not pooled else _browser_guard()
        with slot, _sync_playwright() as pw:
            browser = _launch_browser(pw, headless=headless)
            context = _new_context(browser, storage_state_path,
                                   viewport={"width": 1280, "height": 900})
            page = context.new_page()
            page.set_default_timeout(30_000)
            try:
                handle = _goto_own_profile(page, handle)
                return {**_profile_header(page, handle, wait_ms=20_000), "handle": handle}
            finally:
                context.close()
                browser.close()

    @_failover
    def _read_user_profile(self, storage_state_path: str, handle: str,
                           limit: int, headless: bool,
                           lock_timeout: float = 45.0,
                           tab_budget_seconds: float = 18.0,
                           replies_limit: int = 0,
                           replies_budget_seconds: float = 0.0,
                           history_windows: Optional[List[List[str]]] = None,
                           history_budget_seconds: float = 10.0,
                           history_per_window: int = 40,
                           include_replies: bool = True) -> Dict[str, Any]:
        """Scrape a target user's bio + tweets + replies (for persona cloning).

        ``include_replies=False``: original tweets only — no ``/with_replies`` tab and no
        history search (persona cloning since 2026-11-01 builds the voice from up to 70
        originals; ``replies_limit=0`` alone would still read the tab with a default cap).

        Reads ``x.com/<handle>`` for original tweets and ``/with_replies`` for
        the reply/discussion style, in ONE browser session. Tweets not authored
        by the target (retweets/quoted context cards) are filtered out by
        matching the handle.

        ``history_windows``: ``[[since, until], ...]`` (YYYY-MM-DD) — بحث
        ``from:<handle>`` في فترات أقدم، لأن التبويبين يعيدان الأحدث فقط: هوية
        مأخوذة من آخر أسبوعين هي «مواضيع المرحلة» لا الشخصية.
        """
        from app.x.modules.x_actions import _launch_browser

        bio_js = r"""
        () => {
          const pick = sel => { const e = document.querySelector(sel); return e ? e.innerText.trim() : ''; };
          return {
            display_name: pick('div[data-testid="UserName"] span'),
            bio: pick('div[data-testid="UserDescription"]'),
            followers: pick('a[href$="/verified_followers"] span, a[href$="/followers"] span'),
          };
        }
        """

        want = max(5, int(limit))
        target = f"@{handle.lower()}"
        profile: Dict[str, Any] = {"handle": f"@{handle}"}
        # ميزانية زمنية لكل تبويب: التمرير عشر مرات ثابتة كان يستهلك ~14 ثانية
        # لكل تبويب حتى لو توقّف وصول الجديد، فتتضخّم العملية بلا فائدة.
        budget = float(tab_budget_seconds)

        def _collect(page, url: str, cap: int, navigate: bool = True,
                     exclude: Optional[set] = None,
                     with_context: bool = False) -> List[Dict[str, Any]]:
            """اجمع منشورات الحساب الهدف من الصفحة الحالية بميزانية زمنية.

            ``exclude``: روابط معروفة مسبقاً (تغريدات الملف) — تُستثنى **ويُقاس
            التقدّم على الجديد فقط**، وإلا فأول شاشة من تبويب الردود تُكرّر
            تغريدات الملف فيبدو أنه «لا جديد» ويتوقف الجمع فوراً (كانت النتيجة
            ردّاً واحداً بينما أسلوب الردود نصف الشخصية المستنسخة).
            """
            skip = exclude or set()
            seen: Dict[str, Dict[str, Any]] = {}
            if navigate:
                _goto(page, url, wait_until="domcontentloaded")
                _guard_captcha(page)
            try:
                _wait_cards(page, 'article[data-testid="tweet"]', 15_000)
            except Exception:  # noqa: BLE001
                logger.info("no tweet cards at %s (empty/protected profile?)", url)
                return []
            deadline = time.time() + budget
            idle_rounds = 0
            while time.time() < deadline:
                try:
                    batch = page.evaluate(_EXTRACT_JS) or []
                except Exception:  # noqa: BLE001
                    batch = []
                before = len(seen)
                prev = None
                for t in batch:
                    u = t.get("url")
                    # فقط ما كتبه الحساب الهدف نفسه (نستبعد بطاقات الاقتباس/الرتويت)
                    if (u and u not in seen and u not in skip
                            and (t.get("handle") or "").lower() == target):
                        item = _with_metrics(t)
                        # سياق الرد: في تبويب الردود تظهر التغريدة المردود عليها
                        # بطاقةً مباشرةً فوق الرد. بدونها لا يُعرف «كيف» يرد الحساب
                        # (على اتفاق؟ هجوم؟ سؤال؟) وهذا نصف الشخصية.
                        if with_context and prev and prev.get("text"):
                            item["in_reply_to"] = {
                                "handle": prev.get("handle", ""),
                                "text": (prev.get("text") or "")[:400],
                                "self": (prev.get("handle") or "").lower() == target,
                            }
                        seen[u] = item
                    prev = t
                if len(seen) >= cap:
                    break
                # توقّف مبكر: ثلاث تمريرات بلا أي جديد = نهاية المحتوى المتاح
                idle_rounds = idle_rounds + 1 if len(seen) == before else 0
                if idle_rounds >= 3:
                    break
                page.mouse.wheel(0, 2600)
                page.wait_for_timeout(900)
            return list(seen.values())[:cap]

        def _collect_cells(url: str, cap: int, seconds: float, pairing: bool,
                           skip: set) -> Dict[str, Dict[str, Any]]:
            """اجمع بطاقات الحساب من تبويب الردود/البحث مصنّفةً (رد بسياق / بلا سياق / أصلي).

            اللقطة تتغيّر مع التمرير (قائمة افتراضية): بطاقة رآها المتصفح أولاً بلا أصلها
            قد تظهر لاحقاً مع أصلها، فنحتفظ بأفضل تصنيف لكل رابط (بسياق > بلا سياق > أصلي).
            """
            rank = {"pairs": 3, "loose": 2, "originals": 1}
            found: Dict[str, Dict[str, Any]] = {}
            _goto(page, url, wait_until="domcontentloaded")
            _guard_captcha(page)
            try:
                _wait_cards(page, 'article[data-testid="tweet"]', 15_000)
            except Exception:  # noqa: BLE001
                logger.info("no tweet cards at %s", url)
                return found
            deadline = time.time() + seconds
            idle = 0
            while time.time() < deadline:
                try:
                    cells = page.evaluate(_CELLS_JS) or []
                except Exception:  # noqa: BLE001
                    cells = []
                def count() -> int:  # تبويب الردود يُقاس بالردود، والبحث بكل البطاقات
                    return sum(1 for v in found.values() if not pairing or v["kind"] != "originals")

                before = count()
                for kind, items in pair_cells(cells, target, pairing).items():
                    for it in items:
                        u = it.get("url")
                        if not u or u in skip:
                            continue
                        old = found.get(u)
                        if old is None or rank[kind] > rank[old["kind"]]:
                            found[u] = {"kind": kind, "item": _with_metrics(it)}
                got = count()
                if got >= cap:
                    break
                # تبويب الردود يحمّل ببطء كلما تعمّقنا: ست جولات بلا جديد = نهاية المتاح
                idle = idle + 1 if got == before else 0
                if idle >= 6:
                    break
                page.mouse.wheel(0, 2600)
                page.wait_for_timeout(1000)
            return found

        started = time.time()
        with _browser_slot(lock_timeout), _sync_playwright() as pw:
            browser = _launch_browser(pw, headless=headless)
            context = _new_context(browser, storage_state_path,
                                   viewport={"width": 1280, "height": 900})
            page = context.new_page()
            page.set_default_timeout(30_000)
            try:
                # 1) الصفحة الرئيسية: البايو + التغريدات الأصلية (تحميل واحد فقط —
                #    كان الكود يعيد الانتقال إلى نفس الرابط مرتين بلا داعٍ)
                # أول تحميل عبر جلسة بروكسي سكني باردة قد يتجاوز 30 ث (قيس 2026-10-25:
                # فشل الاستنساخ بمهلة goto، وطلب HTML نفسه أخذ 15.5 ث بارداً ثم 1.4-2.4 ث
                # دافئاً، والإعادة نجحت في 7.5 ث) — إعادة واحدة بمهلة أطول، ثم فشل صريح.
                try:
                    _goto(page, f"https://x.com/{handle}", wait_until="domcontentloaded")
                except Exception as exc:  # noqa: BLE001
                    if "Timeout" not in str(exc):
                        raise
                    logger.warning("read_user_profile @%s: goto timeout — إعادة واحدة", handle)
                    _goto(page, f"https://x.com/{handle}", wait_until="domcontentloaded",
                          timeout=60_000)
                _guard_captcha(page)
                try:
                    _wait_cards(page, 'div[data-testid="UserName"]', 20_000)
                    profile.update(page.evaluate(bio_js) or {})
                except Exception:  # noqa: BLE001
                    logger.info("profile header not found for @%s", handle)
                profile["tweets"] = _collect(
                    page, f"https://x.com/{handle}", want, navigate=False)
                # 2) تبويب الردود: بطاقات مصنّفة بالخلايا (الأصل الحقيقي لكل رد)، بميزانية
                #    أطول لأن الردود نصف الشخصية. أي خطأ لا يُسقط العملية.
                tweet_urls = {t["url"] for t in profile.get("tweets", [])}
                profile["replies"] = []
                if include_replies:
                    cap = int(replies_limit or max(6, want // 2))
                    try:
                        found = _collect_cells(f"https://x.com/{handle}/with_replies", cap,
                                               float(replies_budget_seconds or budget), True, tweet_urls)
                    except Exception as exc:  # noqa: BLE001
                        logger.info("replies tab failed for @%s: %s", handle, exc)
                        found = {}
                    profile["replies"] = [v["item"] for v in found.values() if v["kind"] != "originals"]
                    # منشورات أصلية ظهرت في تبويب الردود ولم تظهر في الملف (أقدم) تُضاف للعيّنة
                    profile["tweets"] += [v["item"] for v in found.values() if v["kind"] == "originals"]
                else:
                    profile["tweets"] = profile["tweets"][:want]
                # 3) فترات أقدم بالبحث: ردود بلا سياق (البحث يخفي الأصل) وتغريدات أصلية
                known = {t["url"] for t in profile["tweets"]} | {r["url"] for r in profile["replies"]}
                for since, until in ((history_windows or []) if include_replies else [])[:8]:
                    q = f"from:{handle} since:{since} until:{until}"
                    try:
                        found = _collect_cells(
                            "https://x.com/search?f=live&q=" + q.replace(" ", "%20").replace(":", "%3A"),
                            int(history_per_window), float(history_budget_seconds), False, known)
                    except Exception as exc:  # noqa: BLE001
                        logger.info("history window %s..%s failed for @%s: %s", since, until, handle, exc)
                        continue
                    for v in found.values():
                        v["item"]["source"] = "history"
                        known.add(v["item"]["url"])
                        (profile["replies"] if v["kind"] != "originals" else profile["tweets"]).append(v["item"])
            finally:
                context.close()
                browser.close()
        profile["scrape_seconds"] = round(time.time() - started, 1)

        profile["tweet_count"] = len(profile.get("tweets", []))
        profile["reply_count"] = len(profile.get("replies", []))
        dates = sorted(str(x.get("created_at") or "")[:10]
                       for x in profile.get("tweets", []) + profile.get("replies", []) if x.get("created_at"))
        profile["coverage"] = {
            "from": dates[0] if dates else "", "to": dates[-1] if dates else "",
            "days": len(set(dates)),
            "pairs": sum(1 for r in profile.get("replies", []) if r.get("in_reply_to")),
            "history_items": sum(1 for x in profile.get("tweets", []) + profile.get("replies", [])
                                 if x.get("source") == "history"),
        }
        return profile

    @_failover
    def _read_trends(self, storage_state_path: str, limit: int, headless: bool) -> List[Dict[str, Any]]:
        """Read the account's own Trending tab (what X shows THIS account)."""
        from app.x.modules.x_actions import _launch_browser

        with _browser_guard(), _sync_playwright() as pw:
            browser = _launch_browser(pw, headless=headless)
            context = _new_context(browser, storage_state_path,
                                   viewport={"width": 1280, "height": 900})
            page = context.new_page()
            page.set_default_timeout(60_000)
            try:
                _goto(page, "https://x.com/explore/tabs/trending", wait_until="domcontentloaded")
                _guard_captcha(page)
                _wait_cards(page, '[data-testid="trend"]', 45_000)
                page.wait_for_timeout(1200)
                trends = page.evaluate(_TRENDS_JS) or []
            finally:
                context.close()
                browser.close()

        return trends[:limit]
