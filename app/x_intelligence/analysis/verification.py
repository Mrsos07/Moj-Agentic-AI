"""محرك التحقق من الادعاءات العامة.

الحكم لا يعتمد على رأي النموذج وحده: «مدعوم» أو «متعارض» يتطلبان مصدراً واحداً على الأقل مستشهداً به،
وإلا فالنتيجة «الأدلة غير كافية» أو «غير قابل للتحقق حالياً».
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

import httpx

from .. import memory
from ..ai import llm
from ..config import get_settings
from ..models import XIError, envelope, log, parse_time
from ..textproc import domain_of

SUPPORTED, CONTRADICTED, INSUFFICIENT, UNVERIFIABLE = (
    "مدعوم بالأدلة", "متعارض مع الأدلة", "الأدلة غير كافية", "غير قابل للتحقق حاليا")

_transport: httpx.AsyncBaseTransport | None = None
_TAG = re.compile(r"<[^>]+>")
_DATE = re.compile(r"(20\d{2}|19\d{2})-(\d{2})-(\d{2})")


def set_transport(transport) -> None:
    global _transport
    _transport = transport


async def web_search(query: str, count: int = 6) -> list[dict]:
    """يعيد [{title, url, snippet, published}]. يرفع XIError إذا لم يُضبط مزوّد بحث."""
    s = get_settings()
    if s.search_provider == "none":
        raise XIError("search_unavailable", "لم يُضبط مزوّد بحث (XI_SEARCH_PROVIDER = brave | tavily | searxng)")
    try:
        async with httpx.AsyncClient(timeout=30, transport=_transport) as client:
            if s.search_provider == "brave":
                r = await client.get("https://api.search.brave.com/res/v1/web/search",
                                     params={"q": query, "count": count},
                                     headers={"X-Subscription-Token": s.search_api_key, "Accept": "application/json"})
                r.raise_for_status()
                items = (r.json().get("web") or {}).get("results", [])
                return [{"title": _TAG.sub("", i.get("title", "")), "url": i.get("url", ""),
                         "snippet": _TAG.sub("", i.get("description", "")),
                         "published": i.get("page_age") or i.get("age") or ""} for i in items[:count]]
            if s.search_provider == "tavily":
                r = await client.post("https://api.tavily.com/search",
                                      json={"query": query, "max_results": count, "api_key": s.search_api_key},
                                      headers={"Authorization": f"Bearer {s.search_api_key}"})
                r.raise_for_status()
                return [{"title": i.get("title", ""), "url": i.get("url", ""), "snippet": i.get("content", "")[:500],
                         "published": i.get("published_date", "") or ""} for i in r.json().get("results", [])[:count]]
            if s.search_provider == "searxng":
                r = await client.get(f"{s.search_base_url}/search", params={"q": query, "format": "json"})
                r.raise_for_status()
                return [{"title": i.get("title", ""), "url": i.get("url", ""), "snippet": i.get("content", "")[:500],
                         "published": i.get("publishedDate", "") or ""} for i in r.json().get("results", [])[:count]]
    except httpx.HTTPError as exc:
        raise XIError("search_failed", f"فشل البحث: {exc}") from exc
    raise XIError("bad_config", f"مزوّد بحث غير معروف: {s.search_provider}")


def _pub_date(value: str) -> datetime | None:
    m = _DATE.search(value or "")
    if not m:
        return None
    try:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=timezone.utc)
    except ValueError:
        return None


async def extract_claims(text: str) -> list[str]:
    """يستخرج الادعاءات الواقعية القابلة للتحقق من نص. بلا نموذج: يعيد النص نفسه ادعاءً واحداً."""
    obj = await llm.chat_json(
        f"النص:\n«{text[:2000]}»\n\n"
        'استخرج الادعاءات الواقعية القابلة للتحقق فقط (وقائع، أرقام، تواريخ، تصريحات منسوبة)، لا الآراء. '
        'أعد JSON: {"claims": ["ادعاء مستقل مصوغ بوضوح"]}. إن لم يوجد ادعاء قابل للتحقق أعد قائمة فارغة.',
        llm.RULES, max_tokens=600)
    if obj is None:
        return [text.strip()[:400]]
    return [c.strip() for c in obj.get("claims", []) if isinstance(c, str) and c.strip()][:6]


async def _judge(claim: str, sources: list[dict]) -> dict | None:
    listing = "\n".join(f"[{i}] {s['title']} — {domain_of(s['url'])} — تاريخ: {s['published'] or 'غير معروف'}\n"
                        f"    {s['snippet'][:400]}" for i, s in enumerate(sources))
    return await llm.chat_json(
        f"الادعاء: «{claim}»\n\nالمصادر المتاحة:\n{listing}\n\n"
        "قارن الادعاء بالمصادر أعلاه فقط، ولا تستخدم معرفتك الخاصة. أعد JSON:\n"
        '{"verdict": "supported|contradicted|insufficient", '
        '"supporting": [أرقام المصادر المؤيدة], "contradicting": [أرقام المصادر المعارضة], '
        '"explanation": "شرح موجز يستشهد بأرقام المصادر", '
        '"old_news": {"is_recirculated": false, "detail": "إن كان الخبر قديماً يُعاد تداوله"}}\n'
        "اختر insufficient إذا لم تتناول المصادر الادعاء مباشرة.",
        llm.RULES, max_tokens=700)


async def verify_one(claim: str, claim_date: datetime | None, max_sources: int) -> dict:
    result = {"claim": claim, "verdict": UNVERIFIABLE, "explanation": "", "sources": [],
              "supporting_sources": [], "contradicting_sources": [], "date_check": {}}
    try:
        sources = await web_search(claim, max_sources)
    except XIError as exc:
        result["explanation"] = exc.message
        return result
    sources = [s for s in sources if s.get("url")]
    if not sources:
        result["explanation"] = "لم يُعثر على مصادر تتناول الادعاء"
        return result
    result["sources"] = [{"index": i, "title": s["title"], "url": s["url"], "domain": domain_of(s["url"]),
                          "published": s["published"]} for i, s in enumerate(sources)]
    # مقارنة التواريخ: مصادر أقدم بكثير من تاريخ تداول الادعاء تدل على خبر قديم معاد تداوله
    dates = [d for d in (_pub_date(s["published"]) for s in sources) if d]
    if dates:
        oldest = min(dates)
        result["date_check"] = {"earliest_source_date": oldest.date().isoformat(),
                                "claim_circulated_at": claim_date.date().isoformat() if claim_date else None}
        if claim_date and (claim_date - oldest).days > 180:
            result["date_check"]["possible_old_news"] = True
            result["date_check"]["note"] = (f"أقدم مصدر يسبق تاريخ التداول بـ {(claim_date - oldest).days} يوماً؛ "
                                            "قد يكون خبراً قديماً يُعاد تداوله")
    judged = await _judge(claim, sources)
    if not judged:
        result["verdict"] = INSUFFICIENT
        result["explanation"] = "وُجدت مصادر لكن لم يتوفر نموذج لغوي لمقارنتها بالادعاء؛ راجع المصادر يدوياً"
        return result
    from .core import ref_indices
    valid = lambda xs: ref_indices(xs, len(sources))
    sup, con = valid(judged.get("supporting")), valid(judged.get("contradicting"))
    verdict = str(judged.get("verdict", "insufficient")).lower()
    # قاعدة صارمة: لا حكم بالدعم أو التعارض دون مصدر مستشهد به
    if verdict == "supported" and sup:
        result["verdict"] = SUPPORTED
    elif verdict == "contradicted" and con:
        result["verdict"] = CONTRADICTED
    else:
        result["verdict"] = INSUFFICIENT
    result["supporting_sources"] = [sources[i]["url"] for i in sup]
    result["contradicting_sources"] = [sources[i]["url"] for i in con]
    result["explanation"] = str(judged.get("explanation", ""))
    old = judged.get("old_news") or {}
    if isinstance(old, dict) and old.get("is_recirculated"):
        result["date_check"]["possible_old_news"] = True
        result["date_check"].setdefault("note", str(old.get("detail", "")))
    return result


async def verify_public_claim(claim: str, claim_date: str | None = None, max_sources: int = 6,
                              extract: bool = True, save: bool = True) -> dict:
    if not claim or not claim.strip():
        raise XIError("invalid_input", "نص الادعاء مطلوب")
    max_sources = max(2, min(10, max_sources))
    when = parse_time(claim_date)
    claims = await extract_claims(claim) if extract and len(claim) > 140 else [claim.strip()]
    if not claims:
        return envelope("verify_public_claim", {
            "input": claim, "results": [],
            "note": "لم يُعثر في النص على ادعاء واقعي قابل للتحقق (قد يكون رأياً)"},
            limitations=["الآراء والتوقعات لا تخضع للتحقق"])
    results = []
    for c in claims:
        cached = memory.cache_get(memory.cache_key("verify", c, max_sources))
        if cached:
            results.append(cached)
            continue
        res = await verify_one(c, when, max_sources)
        if res["sources"]:
            memory.cache_set(memory.cache_key("verify", c, max_sources), res, 6 * 3600)
        results.append(res)
    s = get_settings()
    limitations = ["الحكم مبني على المصادر التي أعادها البحث فقط وقد لا تكون شاملة",
                   "مقتطفات المصادر قد لا تعكس النص الكامل؛ راجع الروابط قبل الاعتماد على النتيجة"]
    if s.search_provider == "none":
        limitations.insert(0, "لم يُضبط مزوّد بحث؛ لا يمكن التحقق من أي ادعاء حالياً")
    with_sources = sum(1 for r in results if r["sources"])
    out = envelope("verify_public_claim", {"input": claim, "results": results,
                                           "verdict_scale": [SUPPORTED, CONTRADICTED, INSUFFICIENT, UNVERIFIABLE]},
                   confidence={"score": round(0.2 + 0.6 * with_sources / len(results), 2) if with_sources else 0.0,
                               "method": "تعتمد على نسبة الادعاءات التي وُجدت لها مصادر؛ ليست ضماناً لصحة الحكم"},
                   limitations=limitations)
    if save and with_sources:
        for r in results:
            if r["sources"]:
                try:
                    await memory.save_analysis("claim", r["claim"][:300], f"{r['verdict']}: {r['explanation'][:300]}", r)
                except Exception as exc:  # pragma: no cover
                    log.warning("failed saving claim: %s", exc)
    return out
