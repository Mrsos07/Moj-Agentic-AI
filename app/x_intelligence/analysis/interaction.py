"""محرك فهم السياق قبل التفاعل، ومولّد الردود السياقية.

المولّد ينتج مسودات للمراجعة البشرية فقط: لا يملك النظام أي قدرة على النشر.
الرد يُبنى على سياق المنشور وحده، لا على تحليل شخصي لصاحب الحساب.
"""
from __future__ import annotations

import asyncio

import httpx
import numpy as np

from .. import memory
from ..ai import embeddings, llm
from ..models import XIError, envelope
from ..textproc import domain_of
from . import post as post_engine
from .media import PublicMediaTransport

_transport: httpx.AsyncBaseTransport | None = None

DIALECTS = {
    "saudi": "اللهجة السعودية العامية كما يكتبها الناس في X لا الفصحى (مفردات مثل: وش، ليش، مره، كذا، ترى، "
             "يعني، أبغى، زين)، باعتدال وبلا تكلف",
    "msa": "العربية الفصحى المبسطة",
    "en": "English, natural and concise",
}


def set_transport(transport) -> None:
    global _transport
    _transport = transport


async def _check_link(url: str) -> dict:
    """فحص رابط خارجي: هل يعمل، وما عنوان الصفحة."""
    info = {"url": url, "domain": domain_of(url), "reachable": None, "title": ""}
    try:
        async with asyncio.timeout(15), httpx.AsyncClient(
                timeout=8, follow_redirects=True, max_redirects=4, trust_env=False,
                transport=_transport or PublicMediaTransport(),
                headers={"User-Agent": "x-intelligence-mcp"}) as client:
            async with client.stream("GET", url) as response:
                info["reachable"] = 200 <= response.status_code < 400
                info["status"] = response.status_code
                info["final_domain"] = domain_of(str(response.url))
                body = ""
                if "html" in response.headers.get("content-type", ""):
                    data = bytearray()
                    async for chunk in response.aiter_bytes(4096):
                        data.extend(chunk)
                        if len(data) >= 20000:
                            break
                    body = data[:20000].decode(response.encoding or "utf-8", errors="replace")
        if body:
            lo = body.lower().find("<title")
            if lo >= 0:
                start = body.find(">", lo) + 1
                end = body.lower().find("</title>", start)
                if end > start:
                    info["title"] = " ".join(body[start:end].split())[:200]
    except (httpx.HTTPError, XIError, TimeoutError) as exc:
        info["reachable"] = False
        info["error"] = exc.message if isinstance(exc, XIError) else "تعذّر فحص الرابط"
    return info


async def build_context(post_ref: str, save: bool = True) -> dict:
    """يشغّل التسلسل الكامل ويعيد ملخص السياق الموحد (قاموساً داخلياً)."""
    analysis = await post_engine.analyze_x_post(post_ref, include_media=True, include_conversation=True, save=False)
    d = analysis["data"]
    links = [l["url"] for l in d["entities"]["links"]][:4]
    link_checks = list(await asyncio.gather(*(_check_link(u) for u in links))) if links else []

    interp = d["interpretation"]
    med = d["media"]
    media_ready = (not med["has_media"]) or med["media_analyzed"]
    blocked = d["media_essential_to_meaning"] and not media_ready
    points = None
    if interp.get("llm_used"):
        media_lines = post_engine._media_digest(med)
        points = await llm.chat_json(
            f"المنشور: «{d['post']['text'][:1200]}»\n"
            f"المقصود الظاهر: {interp.get('apparent_meaning', '')}\n"
            f"نوع الكلام: {interp.get('speech_act', '')}\n"
            + (f"محتوى الوسائط: {media_lines}\n" if media_lines else "")
            + (f"المنشور الأب: «{d['context']['parent_post']['text'][:400]}»\n" if d["context"]["parent_post"] else "")
            + '\nأعد JSON: {"questions_raised": ["أسئلة يطرحها المنشور فعلاً"], '
              '"points_needing_response": ["نقاط تستحق الرد عليها"], '
              '"cautions": ["ما يجب الحذر منه عند الرد: معلومة غير مؤكدة، سخرية، حساسية الموضوع"]}',
            llm.RULES, max_tokens=600)
    summary = {
        "post": d["post"],
        "is_reply": d["context"]["is_reply"],
        "parent_post": d["context"]["parent_post"],
        "quoted_or_reposted": d["context"]["quoted_or_reposted"],
        "apparent_meaning": interp.get("apparent_meaning", ""),
        "speech_act": interp.get("speech_act", ""),
        "is_sarcastic": interp.get("is_sarcastic"),
        "tone": interp.get("tone", ""),
        "media": {"has_media": med["has_media"], "analyzed": med["media_analyzed"],
                  "essential_to_meaning": d["media_essential_to_meaning"],
                  "digest": post_engine._media_digest(med), "errors": med["errors"]},
        "links": link_checks,
        "claims_to_verify": d["claims_to_verify"],
        "questions_raised": (points or {}).get("questions_raised", []),
        "points_needing_response": (points or {}).get("points_needing_response", []),
        "cautions": (points or {}).get("cautions", []),
        "uncertainties": interp.get("uncertainties", []),
        "ready_for_reply": bool(interp.get("llm_used")) and not blocked,
        "not_ready_reason": ("الصورة أو الفيديو جزء أساسي من معنى المنشور ولم يُحلَّل؛ لا يصح الرد اعتماداً على النص وحده"
                             if blocked else ("لم يتوفر نموذج لغوي لفهم المنشور" if not interp.get("llm_used") else "")),
        "steps": ["جلب المنشور", "جلب سياق المحادثة", "تحليل النص",
                  "تحليل الصور" + (" ✓" if med["images"] else " (لا صور)"),
                  "تحليل الفيديو" + (" ✓" if med["videos"] else " (لا فيديو)"),
                  f"فحص الروابط ({len(link_checks)})", f"استخراج الادعاءات ({len(d['claims_to_verify'])})",
                  "تحديد الأسئلة ونقاط الرد", "ملخص سياقي موحد"],
        "analysis_confidence": analysis["confidence"],
        "analysis_limitations": analysis["limitations"],
    }
    if save:
        summary["context_id"] = await memory.save_analysis(
            "context", d["post"]["url"], summary["apparent_meaning"] or d["post"]["text"][:300], summary,
            retention_days=14)
    return summary


async def analyze_before_interaction(post: str) -> dict:
    summary = await build_context(post)
    return envelope("analyze_before_interaction", summary,
                    confidence=summary["analysis_confidence"],
                    limitations=summary["analysis_limitations"] + [
                        "الملخص مخصص لمراجعة بشرية قبل أي تفاعل، ولا يُنشر شيء آلياً"])


async def generate_contextual_reply(post: str | None = None, context_id: str | None = None,
                                    dialect: str = "saudi", tone: str = "هادئ ومحترم", guidance: str = "",
                                    max_chars: int = 280, variants: int = 2) -> dict:
    if dialect not in DIALECTS:
        raise XIError("invalid_input", f"اللهجة يجب أن تكون إحدى: {', '.join(DIALECTS)}")
    max_chars = max(40, min(4000, max_chars))
    variants = max(1, min(3, variants))
    if context_id:
        rec = memory.get_analysis(context_id)
        if not rec or rec["kind"] != "context":
            raise XIError("not_found", "معرّف السياق غير موجود أو انتهت مدته؛ أعد استدعاء analyze_before_interaction")
        ctx = rec["payload"]
        ctx["context_id"] = context_id
    elif post:
        ctx = await build_context(post)       # الفهم أولاً ثم الكتابة: يُستدعى تلقائياً
    else:
        raise XIError("invalid_input", "أدخل رابط المنشور أو معرّف السياق context_id")
    if not ctx["ready_for_reply"]:
        raise XIError("context_not_ready", ctx["not_ready_reason"] or "السياق غير مكتمل لإنشاء رد",
                      {"context_id": ctx.get("context_id")})
    if not llm.available():
        raise XIError("llm_unavailable", "إنشاء الردود يتطلب نموذجاً لغوياً")

    previous = [r["payload"].get("text", "") for r in memory.recent_by_kind("reply_draft", 30)]
    facts = "\n".join(filter(None, [
        f"المنشور (@{ctx['post']['author'].lstrip('@')}): «{ctx['post']['text'][:1200]}»",
        f"المنشور الذي يرد عليه: «{ctx['parent_post']['text'][:400]}»" if ctx.get("parent_post") else "",
        f"المقصود الظاهر: {ctx['apparent_meaning']}",
        f"نوع الكلام: {ctx['speech_act']}" + ("، وفيه سخرية" if ctx.get("is_sarcastic") else ""),
        f"محتوى الوسائط: {ctx['media']['digest']}" if ctx["media"]["digest"] else "",
        "نقاط تستحق الرد: " + "؛ ".join(ctx["points_needing_response"]) if ctx["points_needing_response"] else "",
        "تنبيهات: " + "؛ ".join(ctx["cautions"]) if ctx["cautions"] else "",
        "ادعاءات غير متحقق منها (لا تؤكدها ولا تنفها كحقيقة): "
        + "؛ ".join(c["claim"] for c in ctx["claims_to_verify"][:5]) if ctx["claims_to_verify"] else "",
    ]))
    system = (
        "أنت تكتب مسودة رد على منشور في منصة X ليراجعها إنسان قبل نشرها. القواعد:\n"
        f"- اكتب بـ {DIALECTS[dialect]}. النبرة: {tone}.\n"
        f"- الحد الأقصى {max_chars} حرفاً لكل رد.\n"
        "- رد على مضمون المنشور نفسه، بأسلوب بشري طبيعي بلا عبارات آلية أو متكلفة.\n"
        "- لا تختلق أي معلومة أو رقم أو مصدر غير موجود في السياق. إن احتجت معلومة غير متوفرة فاسأل عنها بدل اختلاقها.\n"
        "- لا إساءة ولا تشهير ولا تهديد ولا تعميم على فئة.\n"
        "- لا تخاطب الشخص بناء على افتراضات عن هويته أو انتمائه.\n"
        "- أعد JSON فقط."
    )
    drafts: list[dict] = []
    attempts = 0
    while len(drafts) < variants and attempts < variants + 3:
        attempts += 1
        avoid = [d["text"] for d in drafts] + previous[:8]
        obj = await llm.chat_json(
            facts + (f"\n\nتوجيه من المستخدم: {guidance}" if guidance else "")
            + ("\n\nردود سابقة يجب ألا تكرر صياغتها:\n" + "\n".join(f"- {a}" for a in avoid) if avoid else "")
            + '\n\nأعد JSON: {"reply": "نص الرد", "basis": "على أي جزء من السياق اعتمد الرد"}',
            system, max_tokens=500)
        if not obj or not str(obj.get("reply", "")).strip():
            continue
        text = str(obj["reply"]).strip().strip('"«»')
        if len(text) > max_chars:
            continue                           # تجاوز الحد: تُرفض المسودة وتُعاد المحاولة
        if await _too_similar(text, [d["text"] for d in drafts] + previous):
            continue
        drafts.append({"text": text, "chars": len(text), "basis": str(obj.get("basis", ""))})
    if not drafts:
        raise XIError("generation_failed", "تعذّر إنشاء رد يلتزم بالحد الأقصى للأحرف وعدم التكرار؛ حاول بتوجيه مختلف")
    for d in drafts:
        d["draft_id"] = await memory.save_analysis(
            "reply_draft", ctx["post"]["url"], d["text"], {"text": d["text"], "dialect": dialect,
                                                          "context_id": ctx.get("context_id")}, retention_days=30)
    return envelope("generate_contextual_reply", {
        "status": "مسودة بانتظار المراجعة البشرية",
        "published": False,
        "requires_human_review": True,
        "post_url": ctx["post"]["url"],
        "context_id": ctx.get("context_id"),
        "dialect": dialect, "max_chars": max_chars,
        "drafts": drafts,
        "review_checklist": [
            "هل الرد يطابق مضمون المنشور وسياقه؟",
            "هل فيه أي معلومة تحتاج مصدراً؟",
            "هل النبرة مناسبة وخالية من الإساءة؟",
        ] + ([f"تنبيه: {c}" for c in ctx["cautions"]] if ctx["cautions"] else []),
    }, limitations=["المسودات لا تُنشر آلياً؛ النظام لا يملك صلاحية النشر",
                    "الرد مبني على سياق المنشور فقط وقد يفوته ما لم يظهر في البيانات المتاحة"])


async def _too_similar(text: str, others: list[str], threshold: float = 0.88) -> bool:
    others = [o for o in others if o]
    if not others:
        return False
    vecs, _ = await embeddings.embed_stable([text] + others)
    return bool(np.max(vecs[1:] @ vecs[0]) >= threshold)
