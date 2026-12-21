"""
فيديو الموضوع للمنشور — بعد كتابة المحتوى وقبل النشر (الفيديو أولاً متى طابق، قرار المالك 2026-12-16).

المصادر بترتيب أولوية المالك:
1. **فيديو X حقيقي للحدث** (بحساب الموظف): بحث ``filter:native_video`` عن موضوع المنشور، ترتيب المرشّحين
   بمطابقة نصّهم للمنشور، ثم ``read_tweet`` (رابط mp4 والمدة والتاريخ) وفحص رؤية للقطة المعاينة (المطابقة
   والسلامة)، وفحص عميق اختياري للفيديو نفسه (لقطات + كلام عبر X Intelligence).
   - ``upload`` (افتراضي): يُرفق ملف mp4 بالمنشور **مع نسبة المصدر في النص** («🎥 @الحساب»).
   - ``embed``: رابط الفيديو في النص (``/video/1``) فيعرضه X داخل التغريدة منسوباً «من @الحساب» — بلا تنزيل.
     يُستخدم تلقائياً أيضاً إن تجاوز الفيديو حد الرفع (140 ثانية) أو فشل رفعه.
2. **فيديو مخزون مرخّص** (Pixabay) يطابق المنشور حرفياً.
3. لا فيديو مطابق ⇒ ``None``: يكمل المسار المعتاد (صورة مخزون ثم صورة مولّدة).

ضوابط: لا فيديو من حساب الموظف نفسه، ولا أقدم من ``topic_video_max_age_days`` (14 — لا لقطات قديمة تُعاد
كأنها جديدة)، ولا الملف نفسه خلال 30 يوماً، ولا منشور رأي/تحليل مجرد (لا مشهد يُصوَّر)، والنص مع النسبة ≤ 280.
الإعدادات لكل موظف: ``topic_video`` (auto | off)، ``topic_video_mode`` (upload | embed)،
``topic_video_sources`` (["x", "pixabay"])، ``topic_video_deep_check`` (true).
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Dict, List, Optional

if TYPE_CHECKING:  # pragma: no cover
    from ..cognition.context import ExecutionContext

logger = logging.getLogger("aeos.topic_video")

#: حد X للرفع لغير المشتركين (ثوانٍ)؛ ما زاد يُضمَّن رابطاً بدل الرفع
UPLOAD_MAX_SECONDS = 140
MIN_SECONDS = 3
_MIN_SCORE = 7
_TWEET_LIMIT = 280
_STATUS = re.compile(r"/status(?:es)?/(\d+)")


def _rules(context) -> Dict[str, Any]:
    return getattr(context.config, "business_rules", None) or {}


def enabled(context) -> bool:
    return str(_rules(context).get("topic_video", "auto")).lower() not in ("off", "false", "0", "no")


def mode(context) -> str:
    return "embed" if str(_rules(context).get("topic_video_mode", "upload")).lower() == "embed" else "upload"


def sources(context) -> List[str]:
    raw = _rules(context).get("topic_video_sources") or ["x", "pixabay"]
    return [s for s in raw if s in ("x", "pixabay")] if isinstance(raw, list) else ["x", "pixabay"]


def _weighted_len(text: str) -> int:
    """طول X التقريبي: الروابط 23 حرفاً."""
    return len(re.sub(r"https?://\S+", "x" * 23, text or ""))


def fits(text: str, suffix: str) -> bool:
    return _weighted_len(text + suffix) <= _TWEET_LIMIT


# ─────────────────────────── التخطيط ───────────────────────────
def _plan(context, text: str, topic: str, params: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    llm = getattr(context, "llm", None)
    if llm is None or not getattr(llm, "available", False):
        return None
    hint = str(params.get("hashtag") or params.get("trend") or params.get("research_query") or topic or "")[:120]
    out = llm.complete_json(
        system='أعد JSON فقط: {"filmable":true,"x_query":"كلمات بحث","stock_queries":["english words"]}',
        prompt=(f"المنشور:\n{text[:600]}\n" + (f"الموضوع: {hint}\n" if hint else "") +
                "\nهل للمنشور **حدث أو مشهد ملموس يُصوَّر فيديو** (حدث، مكان، منشأة، طقس، رياضة، تصريح مصوّر)؟ "
                "الرأي والنصيحة والتحليل المجرد ← filmable=false.\n"
                "x_query: 2-5 كلمات بلغة المنشور تصف الحدث نفسه كما يكتبه الناس في X (بلا هاشتاقات وبلا "
                "أسماء حسابات). stock_queries: كلمتا بحث إنجليزيتان حرفيتان للمشهد في مكتبة فيديو مخزون."),
        temperature=0.2) or {}
    if not isinstance(out, dict) or not out.get("filmable"):
        return None
    q = re.sub(r"[#@]\S*", " ", str(out.get("x_query") or hint)).strip()[:80]
    stock = [re.sub(r"[^A-Za-z0-9 \-]", " ", str(s)).strip()[:60] for s in out.get("stock_queries") or []]
    return {"x_query": q, "stock_queries": [s for s in stock if s][:2]}


# ─────────────────────────── X ───────────────────────────
def _search_x(context, query: str) -> List[Dict[str, Any]]:
    from ..mcp.base import MCPRequest

    r = context.mcp.call(MCPRequest.for_x_read(context.config, "search_tweets", {
        "query": f"{query} filter:native_video -filter:replies", "mode": "top", "limit": 12, "headless": True}))
    return (r.data.get("tweets") or []) if r.success else []


def _read(context, url: str) -> Optional[Dict[str, Any]]:
    from ..mcp.base import MCPRequest

    r = context.mcp.call(MCPRequest.for_x_read(context.config, "read_tweet",
                                               {"url": url, "headless": True, "replies_limit": 0}))
    return r.data if r.success else None


def _rank(context, text: str, cands: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    listing = "\n".join(f"{i + 1}. {c.get('handle', '')}: {str(c.get('text') or '')[:220]}" for i, c in enumerate(cands))
    try:
        out = context.llm.complete_json(
            system='أعد JSON فقط: {"scores":[{"n":1,"score":0-10}]}',
            prompt=(f"منشوري:\n{text[:500]}\n\nتغريدات فيها فيديو:\n{listing}\n\n"
                    "قيّم كل تغريدة 0-10: هل فيديوها (كما يدل نصّها) عن **الحدث نفسه** في منشوري؟ 10 = الحدث نفسه، "
                    "7 = الموضوع نفسه بوضوح، ≤4 = موضوع آخر أو إعلان أو محتوى ترويجي أو ساخر."),
            temperature=0) or {}
        scores = {int(s.get("n")): float(s.get("score") or 0) for s in out.get("scores") or []
                  if str(s.get("n", "")).isdigit()}
    except Exception:  # noqa: BLE001 - بلا تقييم لا نختار
        return []
    ranked = sorted((n for n, s in scores.items() if s >= _MIN_SCORE and 0 < n <= len(cands)), key=lambda n: -scores[n])
    return [dict(cands[n - 1], _score=scores[n]) for n in ranked]


def _vision_check(text: str, preview: str) -> Optional[bool]:
    """لقطة معاينة الفيديو عبر بوابة موج: تطابق المنشور، وآمنة (بلا عنف دموي/عري/إساءة). None = تعذّر الفحص."""
    if not preview:
        return None
    try:
        from app.core import llm_gateway as GW
        from app.core.llm_provider import resolve_llm

        ep = resolve_llm()
        if not ep.available:
            return None
        r = GW.chat(ep, task="media_check", temperature=0, max_tokens=120, timeout=45, messages=[
            {"role": "system", "content": (
                "You check a video (one preview frame) before a news account on X posts it. Reply JSON only: "
                '{"match": true|false, "safe": true|false, "reason": "short"}. match=true only if the clip is the '
                "same kind of event/scene as the post. safe=false for gore, graphic injury, nudity, hate symbols, "
                "or a frame that is clearly an ad/promo.")},
            {"role": "user", "content": [{"type": "text", "text": f"Post: {text[:500]}"},
                                         {"type": "image_url", "image_url": {"url": preview, "detail": "low"}}]}])
        m = re.search(r"\{.*\}", r.text or "", re.S)
        if not m:
            return None
        v = json.loads(m.group(0))
        return bool(v.get("match")) and bool(v.get("safe", True))
    except Exception as exc:  # noqa: BLE001
        logger.info("topic video vision check skipped: %s", exc)
        return None


def _deep_check(context, text: str, video_url: str) -> Optional[bool]:
    """الفيديو نفسه (لقطات + كلام عبر X Intelligence) ثم حكم: هل يطابق المنشور؟ None = تعذّر."""
    try:
        from . import interaction_intel as II

        env = II.analyze_now(context, "media", video_url)
        if not env.get("ok"):
            return None
        d = env.get("data") or {}
        summary = str(d.get("summary") or "")
        speech = str((d.get("transcript") or {}).get("text") or "")[:600]
        if not summary and not speech:
            return None
        out = context.llm.complete_json(
            system='أعد JSON فقط: {"match":true,"misleading":false}',
            prompt=(f"منشوري:\n{text[:500]}\n\nملخص فيديو مرشّح:\n{summary[:700]}\n"
                    + (f"كلام الفيديو: {speech}\n" if speech else "") +
                    "match: هل الفيديو عن الحدث نفسه؟ misleading: هل إرفاقه يضلّل القارئ (حدث آخر، مكان آخر، تاريخ قديم)؟"),
            temperature=0) or {}
        return bool(out.get("match")) and not bool(out.get("misleading"))
    except Exception as exc:  # noqa: BLE001
        logger.info("topic video deep check skipped: %s", exc)
        return None


def _age_ok(raw: str, max_days: int) -> bool:
    if not raw:
        return True
    for parse in (lambda s: datetime.strptime(s, "%a %b %d %H:%M:%S %z %Y"),
                  lambda s: datetime.fromisoformat(s.replace("Z", "+00:00"))):
        try:
            d = parse(str(raw))
            d = d if d.tzinfo else d.replace(tzinfo=timezone.utc)
            return datetime.now(timezone.utc) - d <= timedelta(days=max_days)
        except ValueError:
            continue
    return True


def _from_x(context, text: str, plan: Dict[str, Any], used: set, trail: List[str]) -> Optional[Dict[str, Any]]:
    own = "@" + str(getattr(context.config, "account_username", "") or "").lower().lstrip("@")
    cands = [c for c in _search_x(context, plan["x_query"])
             if _STATUS.search(str(c.get("url") or "")) and str(c.get("handle") or "").lower() != own
             and f"x:{_STATUS.search(c['url']).group(1)}" not in used]
    trail.append(f"x: {len(cands)} مرشّحاً لـ«{plan['x_query']}»")
    if not cands:
        return None
    max_age = int(_rules(context).get("topic_video_max_age_days", 14) or 14)
    deep = bool(_rules(context).get("topic_video_deep_check", True))
    for cand in _rank(context, text, cands[:10])[:3]:
        data = _read(context, cand["url"])
        tw = (data or {}).get("tweet") or {}
        vid = next((m for m in tw.get("media") or [] if m.get("type") == "video" and m.get("url")), None)
        tag = f"{cand.get('handle', '')}:{cand['_score']:g}"
        if not vid:
            trail.append(f"{tag}: بلا ملف فيديو قابل للقراءة")
            continue
        secs = (vid.get("duration_ms") or 0) / 1000
        if secs and secs < MIN_SECONDS:
            trail.append(f"{tag}: قصير جداً ({secs:.0f} ث)")
            continue
        if not _age_ok(tw.get("created_at") or cand.get("created_at") or "", max_age):
            trail.append(f"{tag}: أقدم من {max_age} يوماً")
            continue
        seen = _vision_check(text, vid.get("preview_url") or "")
        if seen is False:
            trail.append(f"{tag}: رفضه فحص الرؤية (مطابقة/سلامة)")
            continue
        if deep and secs <= UPLOAD_MAX_SECONDS:
            ok = _deep_check(context, text, vid["url"])
            if ok is False:
                trail.append(f"{tag}: الفحص العميق (لقطات + كلام) لا يطابق")
                continue
            trail.append(f"{tag}: الفحص العميق {'طابق' if ok else 'تعذّر'}")
        elif seen is None and cand["_score"] < 9:
            trail.append(f"{tag}: تعذّر الفحص والمطابقة غير كافية")
            continue
        handle = str(tw.get("handle") or cand.get("handle") or "").strip()
        status = str(tw.get("url") or cand["url"]).split("?")[0].rstrip("/")
        return {"source": "x", "id": f"x:{_STATUS.search(status).group(1)}", "handle": handle,
                "tweet_url": status, "video_url": vid["url"], "seconds": secs, "score": cand["_score"]}
    return None


# ─────────────────────────── القرار ───────────────────────────
def find(context: "ExecutionContext", text: str, topic: str = "", params: Optional[Dict[str, Any]] = None,
         fit_text: Optional[str] = None, preview: bool = False) -> Optional[Dict[str, Any]]:
    """{"media_url", "text_suffix", "mode", "source", ...} أو None (فيكمل مسار الصور المعتاد). لا يرمي.
    ``fit_text``: النص الذي تُلحق به النسبة/الرابط (رأس الثريد) إن اختلف عن نص المطابقة.
    ``preview``: بحث وفحص بلا تسجيل الملف «مستخدماً» (أداة اللوحة/المنسّق) — لا يُستهلك قبل نشره فعلاً."""
    params = params or {}
    log: Dict[str, Any] = {"picked": None, "trail": []}
    context.scratch["topic_video"] = log
    if not enabled(context) or not (text or "").strip() or params.get("no_media"):
        log["trail"].append("مطفأ أو بلا نص")
        return None
    try:
        from . import stock_media as SM

        plan = _plan(context, text, topic, params)
        if not plan:
            log["trail"].append("لا مشهد يُصوَّر في المنشور (رأي/تحليل) — لا فيديو")
            return None
        log["plan"] = plan
        used = set((SM._used().get(context.config.id) or {}).keys())
        srcs = sources(context)
        if "x" in srcs and plan["x_query"] and getattr(context, "mcp", None) is not None:
            hit = _from_x(context, text, plan, used, log["trail"])
            if hit:
                out = _decide_x(context, fit_text if fit_text is not None else text, hit, log["trail"])
                if out:
                    return _done(context, log, out, mark=not preview)
        if "pixabay" in srcs and SM.available(context):
            url = SM.find(context, text, topic, kind="video", queries=plan["stock_queries"] or None, mark=not preview)
            if url:
                stock = context.scratch.get("stock_media") or {}
                return _done(context, log, {"source": "pixabay", "mode": "upload", "media_url": url, "text_suffix": "",
                                            "id": f"video:{stock.get('id', '')}", "page_url": stock.get("page_url", "")},
                             mark=False)
            log["trail"].append("pixabay: لا فيديو مخزون مطابق")
        return None
    except Exception as exc:  # noqa: BLE001 - الفيديو تحسين: لا يُسقط النشر
        logger.warning("topic video failed: %s", exc)
        log["trail"].append(f"خطأ: {type(exc).__name__}")
        return None


def _decide_x(context, text: str, hit: Dict[str, Any], trail: List[str]) -> Optional[Dict[str, Any]]:
    credit = f"\n🎥 {hit['handle']}" if hit["handle"] else ""
    embed = f"\n{hit['tweet_url']}/video/1"
    upload_ok = mode(context) == "upload" and (not hit["seconds"] or hit["seconds"] <= UPLOAD_MAX_SECONDS)
    if upload_ok and fits(text, credit):
        return {**hit, "mode": "upload", "media_url": hit["video_url"], "text_suffix": credit,
                "fallback_suffix": embed if fits(text, embed) else ""}
    if fits(text, embed):
        if upload_ok:
            trail.append("النص مع النسبة يتجاوز 280 ⇒ تضمين منسوب بدل الرفع")
        elif mode(context) == "upload":
            trail.append(f"الفيديو {hit['seconds']:.0f} ث يتجاوز حد الرفع ⇒ تضمين منسوب")
        return {**hit, "mode": "embed", "media_url": "", "text_suffix": embed, "fallback_suffix": ""}
    trail.append("النص طويل لا يتسع للنسبة ولا للرابط ⇒ لا فيديو X")
    return None


def _done(context, log, out, mark: bool = True):
    from . import stock_media as SM

    if mark and out.get("id"):
        SM._mark_used(context.config.id, out["id"])
    log["picked"] = {k: out.get(k) for k in ("source", "mode", "handle", "tweet_url", "seconds", "score", "page_url")}
    try:
        how = {"upload": "رفع الفيديو مع نسبة المصدر", "embed": "تضمين الفيديو منسوباً"}[out["mode"]]
        src = f"من {out.get('handle')} ({out.get('tweet_url')})" if out["source"] == "x" else \
            f"من مكتبة Pixabay المرخّصة {out.get('page_url', '')}"
        context.emit_progress(f"🎬 فيديو للموضوع {src} — {how}", intent="aeos_cycle_media")
    except Exception:  # noqa: BLE001
        pass
    return out
