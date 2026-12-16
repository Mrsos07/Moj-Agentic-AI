"""محرك تحليل المنشور مع سياقه الكامل: الأصل، المحادثة، الاقتباسات، الوسائط، الروابط، الادعاءات."""
from __future__ import annotations

import re

from .. import memory
from ..ai import llm
from ..models import Post, XIError, envelope
from ..providers import get_provider
from ..textproc import detect_lang, domain_of, is_question, tokens
from . import media

_STATUS = re.compile(r"/status(?:es)?/(\d+)")


def post_id_from(ref: str) -> str:
    ref = (ref or "").strip()
    m = _STATUS.search(ref)
    if m:
        return m.group(1)
    if ref.isdigit():
        return ref
    raise XIError("invalid_input", "أدخل رابط المنشور أو رقمه")


async def gather(ref: str, conversation_limit: int = 40) -> dict:
    """يجلب المنشور وسياقه المتاح."""
    provider = get_provider()
    post = await provider.get_post(post_id_from(ref))
    conv = await provider.get_conversation(post, conversation_limit) if conversation_limit else []
    parent = next((p for p in conv if p.id == post.in_reply_to_id), None) if post.in_reply_to_id else None
    replies = [p for p in conv if p.in_reply_to_id == post.id]
    thread = [p for p in conv if p not in replies and p is not parent]
    if conversation_limit and post.in_reply_to_id and parent is None:
        try:
            parent = await provider.get_post(post.in_reply_to_id)
        except XIError as exc:
            provider.notes.append(f"Parent post unavailable: {exc.code}")
    quotes = await provider.get_quotes(post.id, 20) if conversation_limit else []
    quoted = None
    if post.kind in ("quote", "repost") and post.referenced_text:
        quoted = {"text": post.referenced_text, "author": f"@{post.referenced_author}" if post.referenced_author else "",
                  "url": f"https://x.com/i/status/{post.referenced_id}" if post.referenced_id else ""}
    return {"post": post, "parent": parent, "replies": replies, "thread": thread, "quotes": quotes,
            "quoted": quoted, "provider": provider.name, "notes": list(provider.notes)}


async def analyze_media(post: Post, max_images: int = 4) -> dict:
    """تحليل صور وفيديو المنشور تلقائياً."""
    images, videos, errors = [], [], []
    for m in post.media:
        try:
            if m.type == "photo" and len(images) < max_images and m.url:
                res = await media.describe_image_url(m.url, post.text)
                res["source"] = m.url
                images.append(res)
            elif m.type in ("video", "animated_gif") and not videos and m.url:
                res = await media.analyze_post_video(m.url, post.text, save=False)
                videos.append(res["data"])
        except XIError as exc:
            errors.append({"source": m.url, "error": exc.message})
    analyzed = any(i.get("vision_used") for i in images) or any(
        v.get("vision_used") or v.get("transcript", {}).get("available") for v in videos)
    return {"images": images, "videos": videos, "errors": errors, "has_media": bool(post.media),
            "media_analyzed": analyzed}


def _media_digest(m: dict) -> str:
    parts = []
    for i, img in enumerate(m["images"], 1):
        if img.get("vision_used"):
            parts.append(f"صورة {i}: {img.get('description', '')} | نص في الصورة: {img.get('ocr_text', '')}")
    for v in m["videos"]:
        if v.get("summary"):
            parts.append(f"فيديو: {v['summary']}")
        if v.get("transcript", {}).get("text"):
            parts.append(f"كلام الفيديو: {v['transcript']['text'][:600]}")
    return "\n".join(parts)


async def analyze_x_post(post: str, include_media: bool = True, include_conversation: bool = True,
                         save: bool = True) -> dict:
    ctx = await gather(post, 40 if include_conversation else 0)
    p: Post = ctx["post"]
    med = await analyze_media(p) if include_media and p.media else {
        "images": [], "videos": [], "errors": [], "has_media": bool(p.media), "media_analyzed": False}
    digest = _media_digest(med)
    text_tokens = tokens(p.text)
    media_essential = bool(p.media) and len(text_tokens) < 6

    entities = {
        "hashtags": ["#" + h for h in p.hashtags],
        "mentions": ["@" + m for m in p.mentions],
        "links": [{"url": u, "domain": domain_of(u)} for u in p.urls
                  if domain_of(u) not in ("x.com", "twitter.com", "t.co")],
        "named": {"people": [], "organizations": [], "places": [], "note": ""},
    }
    interpretation = {
        "language": detect_lang(p.text),
        "is_question_form": is_question(p.text),
        "llm_used": False,
    }
    claims: list[dict] = []
    obj = None
    if llm.available():
        parent_txt = f"المنشور الذي يرد عليه (@{ctx['parent'].author_username}):\n«{ctx['parent'].text[:500]}»\n\n" \
            if ctx["parent"] else ""
        quoted_txt = f"المنشور المقتبس أو المعاد نشره ({ctx['quoted']['author']}):\n«{ctx['quoted']['text'][:500]}»\n\n" \
            if ctx["quoted"] else ""
        replies_txt = ("أبرز الردود عليه:\n" + "\n".join(f"- {r.text[:200]}" for r in ctx["replies"][:6]) + "\n\n") \
            if ctx["replies"] else ""
        media_txt = f"محتوى الوسائط المرفقة (من التحليل الآلي):\n{digest}\n\n" if digest else (
            "للمنشور وسائط مرفقة لم تُحلَّل؛ لا تفترض محتواها.\n\n" if p.media else "")
        obj = await llm.chat_json(
            f"المنشور (@{p.author_username}، نوعه: {p.kind}):\n«{p.text[:1500]}»\n\n"
            + parent_txt + quoted_txt + replies_txt + media_txt +
            "حلل المنشور في سياقه وأعد JSON بالشكل:\n"
            '{"apparent_meaning": "المقصود الظاهر من المنشور في سياقه", '
            '"speech_act": "خبر منقول|رأي|سؤال حقيقي|سؤال استنكاري|سخرية|دعوة|رد|إعلان|أخرى", '
            '"is_sarcastic": false, "sarcasm_evidence": "", '
            '"literal_vs_intended": "هل المعنى حرفي أم تلميح، ولماذا", '
            '"quoting_vs_endorsing": "هل ينقل كلام غيره أم يتبناه أم ينتقده (إن كان فيه اقتباس أو نقل)", '
            '"relation_to_parent": "تأييد|اعتراض|استفسار|إضافة|سخرية|لا ينطبق", '
            '"dialect": "فصحى|سعودية/خليجية|مصرية|شامية|يمنية|مغاربية|إنجليزية|مختلطة|غير واضح", '
            '"dialect_note": "اللهجة وصف للأسلوب المكتوب فقط ولا تدل على جنسية الكاتب أو موقعه", '
            '"tone": "وصف النبرة", '
            '"people": [], "organizations": [], "places": [], '
            '"claims_to_verify": ["ادعاءات واقعية قابلة للتحقق كما وردت"], '
            '"media_essential_to_meaning": false, '
            '"uncertainties": ["ما لا يمكن الجزم به من النص والسياق المتاح"]}\n'
            "اذكر في people الأسماء المكتوبة صراحة في النص فقط.",
            llm.RULES, max_tokens=1300)
    if obj:
        interpretation.update({
            "llm_used": True,
            "apparent_meaning": obj.get("apparent_meaning", ""),
            "speech_act": obj.get("speech_act", ""),
            "is_sarcastic": bool(obj.get("is_sarcastic", False)),
            "sarcasm_evidence": obj.get("sarcasm_evidence", ""),
            "literal_vs_intended": obj.get("literal_vs_intended", ""),
            "quoting_vs_endorsing": obj.get("quoting_vs_endorsing", ""),
            "relation_to_parent": obj.get("relation_to_parent", "لا ينطبق") if ctx["parent"] else "لا ينطبق",
            "dialect": obj.get("dialect", ""),
            "dialect_note": "اللهجة وصف للأسلوب المكتوب فقط ولا تدل على جنسية الكاتب أو موقعه",
            "tone": obj.get("tone", ""),
            "uncertainties": obj.get("uncertainties", []),
        })
        entities["named"] = {"people": obj.get("people", []), "organizations": obj.get("organizations", []),
                             "places": obj.get("places", []),
                             "note": "أسماء وردت في النص فقط"}
        claims = [{"claim": c, "status": "يحتاج إلى تحقق", "source": "نص المنشور"}
                  for c in obj.get("claims_to_verify", []) or [] if isinstance(c, str) and c.strip()]
        media_essential = media_essential or bool(obj.get("media_essential_to_meaning")) and bool(p.media)
    else:
        interpretation["note"] = "لم يتوفر نموذج لغوي؛ لا تفسير للمقصود أو السخرية أو اللهجة"
    for img in med["images"]:
        for c in img.get("claims_in_image", []) or []:
            claims.append({"claim": c, "status": "يحتاج إلى تحقق", "source": "نص داخل الصورة"})
    for v in med["videos"]:
        for c in v.get("claims", []) or []:
            claims.append({"claim": c, "status": "يحتاج إلى تحقق", "source": "محتوى الفيديو"})

    data = {
        "post": p.public(),
        "context": {
            "is_reply": p.kind == "reply" or bool(p.in_reply_to_id),
            "parent_post": ctx["parent"].public() if ctx["parent"] else None,
            "parent_unavailable": bool(p.in_reply_to_id) and ctx["parent"] is None,
            "quoted_or_reposted": ctx["quoted"],
            "replies_sample": [r.public() for r in ctx["replies"][:10]],
            "replies_available": len(ctx["replies"]),
            "other_thread_posts": [t.public() for t in ctx["thread"][:10]],
            "quotes_sample": [q.public() for q in ctx["quotes"][:10]],
        },
        "entities": entities,
        "interpretation": interpretation,
        "media": med,
        "media_essential_to_meaning": media_essential,
        "claims_to_verify": claims,
    }
    limitations = ["التفسير مبني على النص والسياق المتاح فقط، وقد لا يطابق قصد الكاتب",
                   "سلسلة المحادثة قد تكون ناقصة بحسب ما أتاحه مصدر البيانات"] + ctx["notes"]
    if p.media and not med["media_analyzed"]:
        limitations.append("للمنشور وسائط لم تُحلَّل؛ الفهم قد يكون ناقصاً")
    score = 0.3 + (0.35 if interpretation["llm_used"] else 0) + (0.15 if (ctx["parent"] or not p.in_reply_to_id) else 0) \
        + (0.2 if (not p.media or med["media_analyzed"]) else 0)
    out = envelope("analyze_x_post", data,
                   sample={"provider": ctx["provider"], "context_posts": len(ctx["replies"]) + len(ctx["thread"])
                           + (1 if ctx["parent"] else 0), "quotes": len(ctx["quotes"])},
                   confidence={"score": round(score, 2),
                               "method": "0.30 أساس + 0.35 تفسير بالنموذج + 0.15 توفر المنشور الأب عند الرد "
                                         "+ 0.20 تحليل الوسائط أو عدم وجودها"},
                   limitations=limitations)
    if save:
        out["memory_id"] = await memory.save_analysis(
            "post", p.url, interpretation.get("apparent_meaning") or p.text[:300], {
                "post": data["post"], "interpretation": interpretation, "claims_to_verify": claims,
                "media_essential_to_meaning": media_essential, "media_analyzed": med["media_analyzed"]})
    return out
