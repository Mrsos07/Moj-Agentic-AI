"""محرك تحليل الحسابات: وصف موضوعي للمحتوى العام المنشور.

حدود مقصودة في التصميم:
- لا تصنيف سياسي أو انتماء أو ولاء، ولا درجة «مع/ضد» لأي جهة.
- لا استنتاج للجنسية أو الموقع الحقيقي أو الهوية؛ تُعرض البيانات المعلنة كما هي فقط.
- تحليل حساب واحد في كل استدعاء، ولا يُحفظ في الذاكرة إلا ملخص المواضيع ولمدة قصيرة.
"""
from __future__ import annotations

import re
from collections import Counter

from .. import memory
from ..ai import llm
from ..config import get_settings
from ..models import Post, XIError, envelope, parse_time, sample_info
from ..providers import get_provider
from ..textproc import detect_lang, domain_of, emoji_count, is_question, matches_keywords, tokens
from . import core

_USER = re.compile(r"(?:https?://)?(?:www\.)?(?:x|twitter)\.com/([A-Za-z0-9_]{1,15})", re.I)
DEPTH = {"quick": 100, "standard": 300, "deep": 1000}


def username_from(ref: str) -> str:
    ref = (ref or "").strip()
    m = _USER.match(ref)
    name = m.group(1) if m else ref.lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9_]{1,15}", name):
        raise XIError("invalid_input", "أدخل اسم المستخدم أو رابط الحساب")
    return name


def style_stats(posts: list[Post]) -> dict:
    own = [p for p in posts if p.kind != "repost"]
    n = max(1, len(own))
    langs = Counter(detect_lang(p.text) for p in own)
    return {
        "posts_measured": len(own),
        "avg_length_chars": round(sum(len(p.text) for p in own) / n, 1),
        "question_ratio": round(sum(1 for p in own if is_question(p.text)) / n, 3),
        "hashtags_per_post": round(sum(len(p.hashtags) for p in own) / n, 2),
        "emoji_per_post": round(sum(emoji_count(p.text) for p in own) / n, 2),
        "with_media_ratio": round(sum(1 for p in own if p.media) / n, 3),
        "languages_used": {k: round(v / n, 3) for k, v in langs.most_common()},
    }


def source_reliance(posts: list[Post]) -> dict:
    own = [p for p in posts if p.kind != "repost"]
    skip = ("x.com", "twitter.com", "t.co", "")
    with_links = [p for p in own if any(domain_of(u) not in skip for u in p.urls)]
    domains = Counter(domain_of(u) for p in own for u in set(p.urls) if domain_of(u) not in skip)
    return {
        "posts_with_external_links": len(with_links),
        "share": round(len(with_links) / max(1, len(own)), 3),
        "top_domains": [{"domain": d, "posts": c} for d, c in domains.most_common(10)],
        "note": "تُعرض النطاقات المستشهد بها كما هي؛ موثوقية كل مصدر لا تُقيَّم آلياً",
    }


async def analyze_x_account(account: str, max_posts: int | None = None, since: str | None = None,
                            until: str | None = None, include_original: bool = True,
                            include_replies: bool = True, include_reposts: bool = False,
                            include_quotes: bool = True, depth: str = "standard",
                            focus_topic: str | None = None, save: bool = True) -> dict:
    username = username_from(account)
    kinds = {k for k, on in (("original", include_original), ("reply", include_replies),
                             ("repost", include_reposts), ("quote", include_quotes)) if on}
    if not kinds:
        raise XIError("invalid_input", "اختر نوعاً واحداً على الأقل من المنشورات")
    limit = max_posts or DEPTH.get(depth, 300)
    start, end = parse_time(since), parse_time(until)
    provider = get_provider()
    user = await provider.get_user(username)
    raw = await provider.get_user_posts(username, limit, start, end, kinds)

    unavailable = []
    declared = {
        "name": user.name, "username": f"@{user.username}", "profile_url": user.profile_url,
        "bio": user.bio, "declared_location": user.declared_location,
        "created_at": user.created_at.isoformat() if user.created_at else None,
        "followers": user.followers, "following": user.following, "posts_count": user.posts_count,
        "verified": user.verified, "verified_type": user.verified_type, "public_links": user.urls,
        "note": "بيانات معلنة من صاحب الحساب أو من المنصة. الموقع المعلن واللغة واللهجة وأوقات النشر "
                "ليست دليلاً على الجنسية أو الموقع الحقيقي.",
    }
    for key, label in (("bio", "الوصف الشخصي"), ("declared_location", "الموقع المعلن"),
                       ("created_at", "تاريخ إنشاء الحساب"), ("followers", "عدد المتابعين"),
                       ("verified", "حالة التوثيق")):
        if declared[key] in (None, ""):
            unavailable.append(label)

    coverage = round(len(raw) / user.posts_count, 4) if user.posts_count else None
    sample = sample_info(raw, requested=limit, start=start, end=end, provider=provider.name, extra={
        "kinds_included": sorted(kinds),
        "kinds_collected": dict(Counter(p.kind for p in raw)),
        "coverage_of_account_posts": coverage,
        "coverage_note": "نسبة المنشورات المحللة إلى إجمالي منشورات الحساب المعلن" if coverage is not None
        else "إجمالي منشورات الحساب غير متاح؛ لا يمكن حساب نسبة التغطية",
    })
    limitations = [
        "التقرير يصف المحتوى العام المنشور في العينة فقط، ولا يستنتج نوايا صاحب الحساب أو انتماءه أو ولاءه",
        "لا يتضمن التقرير تصنيفاً سياسياً ولا درجة تأييد أو معارضة لأي جهة",
    ] + provider.notes
    if len(raw) < 5:
        return envelope("analyze_x_account", {
            "declared_identity": declared, "status": "المنشورات المتاحة غير كافية للتحليل",
            "unavailable_information": unavailable + ["تحليل المحتوى (عينة غير كافية)"]},
            sample=sample, confidence={"score": 0.0, "level": "منخفضة", "method": "عينة غير كافية"},
            limitations=limitations)

    prep = core.prepare(raw, spam_filter=False)
    posts = prep.posts + []
    cl = await core.cluster_posts(posts)
    core.topic_keywords(cl, posts)
    core.score_topics(cl, posts, prep.copies)
    llm_used = await core.label_topics(cl, posts, f"منشورات الحساب @{username}")
    topics = [{
        "title": t.title, "description": t.description, "keywords": t.keywords,
        "posts": len(t.members), "share": round(t.share, 3),
        "supporting_posts": [p.public(reason=r) for p, r in core.representatives(t, cl, posts, k=2)],
    } for t in cl.topics if not t.is_misc]

    # تغير المواضيع بمرور الوقت: حصة كل موضوع في ثلاث فترات متساوية
    owner = {posts[i].id: t.title for t in cl.topics for i in t.members}
    evolution = []
    for part in core.split_periods(posts, 3):
        if not part:
            continue
        c = Counter(owner.get(p.id, "متفرقات") for p in part)
        evolution.append({"from": min(p.created_at for p in part).isoformat(),
                          "to": max(p.created_at for p in part).isoformat(), "posts": len(part),
                          "topic_shares": {k: round(v / len(part), 3) for k, v in c.most_common()}})

    style = style_stats(raw)
    style_desc = None
    if llm.available():
        sample_posts = [p for t in cl.topics[:4] for p, _ in core.representatives(t, cl, posts, k=3)]
        style_desc = await llm.chat_json(
            "عينة من منشورات حساب واحد:\n" + "\n".join(f"- {p.text[:220]}" for p in sample_posts)
            + '\n\nأعد JSON: {"content_nature": "طبيعة المحتوى: إخباري|رأي|ترفيهي|تسويقي|تعليمي|شخصي|مختلط مع شرح قصير", '
              '"writing_style": "وصف أسلوب الكتابة: الرسمية، الفصحى أو العامية، طول الجمل، استخدام الأسئلة أو السخرية", '
              '"executive_summary": "ملخص من 3 جمل لما ينشره الحساب في هذه العينة"}\n'
              "صف المحتوى فقط. لا تصف الشخص ولا تخمّن جنسيته أو انتماءه أو دوافعه.",
            llm.RULES, max_tokens=600)
        llm_used = llm_used or bool(style_desc)

    top_posts = sorted([p for p in raw if p.kind != "repost"], key=lambda p: p.engagement, reverse=True)[:5]

    # موضوع التركيز: وصف موضوعي لما نُشر عنه، بلا تصنيف موقف
    s = get_settings()
    keywords = [k.strip() for k in focus_topic.split(",")] if focus_topic else s.focus_keywords
    matched = [p for p in posts if matches_keywords(p.text, keywords)]
    focus: dict = {"keywords": keywords, "matched_posts": len(matched),
                   "share_of_sample": round(len(matched) / max(1, len(posts)), 3)}
    if len(matched) >= 3:
        fcl = await core.cluster_posts(matched)
        core.topic_keywords(fcl, matched)
        core.score_topics(fcl, matched, prep.copies)
        await core.label_topics(fcl, matched, f"منشورات الحساب @{username} المتعلقة بموضوع التركيز")
        focus["sub_topics"] = [{"title": t.title, "description": t.description, "posts": len(t.members),
                                "examples": [p.public(reason=r) for p, r in core.representatives(t, fcl, matched, k=2)]}
                               for t in fcl.topics if not t.is_misc]
        halves = core.split_periods(posts, 2)
        focus["change_over_time"] = [
            {"period": core.fmt_period(min(p.created_at for p in h), max(p.created_at for p in h)),
             "matched": sum(1 for p in h if matches_keywords(p.text, keywords)),
             "share": round(sum(1 for p in h if matches_keywords(p.text, keywords)) / len(h), 3)}
            for h in halves if h]
        reps = [p for t in fcl.topics[:4] for p, _ in core.representatives(t, fcl, matched, k=4)]
        obj = await llm.chat_json(
            "منشورات من حساب واحد حول موضوع محدد:\n" + "\n".join(f"[{i}] {p.text[:240]}" for i, p in enumerate(reps))
            + '\n\nأعد JSON: {"recurring_claims": [{"claim": "ادعاء واقعي متكرر كما ورد", "from": [0]}]}\n'
              "استخرج الادعاءات الواقعية المتكررة فقط كما وردت، دون الحكم عليها ودون وصف موقف صاحب الحساب.",
            llm.RULES, max_tokens=600)
        if obj:
            focus["recurring_claims"] = [
                {"claim": c["claim"], "status": "غير متحقق منه",
                 "posts": [reps[i].url for i in core.ref_indices(c.get("from"), len(reps))]}
                for c in obj.get("recurring_claims", []) or []
                if isinstance(c, dict) and c.get("claim") and core.ref_indices(c.get("from"), len(reps))]
        focus["note"] = ("وصف لما نُشر عن الموضوع مع أمثلة وروابط. لا يتضمن تقييماً لموقف صاحب الحساب "
                         "(تأييد أو معارضة)؛ اقرأ الأمثلة مباشرة.")
    else:
        focus["note"] = "لا توجد منشورات كافية عن موضوع التركيز في هذه العينة"

    tl = core.timeline(posts, weights=prep.copies)
    conf = core.confidence(len(posts), tl, cl.silhouette, cl.backend, llm_used, target=200)
    if coverage is not None and coverage < 0.05:
        limitations.append(f"العينة تغطي {coverage:.1%} فقط من منشورات الحساب؛ قد لا تمثل نشاطه كله")
    if cl.backend == "local-lexical":
        limitations.append("استُخدم تضمين معجمي محلي؛ فصل المواضيع أقل دقة")
    for label, value in (("تفسير أسلوب الكتابة", style_desc), ):
        if not value:
            unavailable.append(label + " (لا نموذج لغوي)")
    data = {
        "executive_summary": (style_desc or {}).get("executive_summary")
        or f"حُلل {len(posts)} منشوراً للحساب @{username}؛ أبرز المواضيع: "
           + "، ".join(t["title"] for t in topics[:3]),
        "declared_identity": declared,
        "content": {
            "nature": (style_desc or {}).get("content_nature", ""),
            "top_topics": topics,
            "topic_evolution": evolution,
            "writing_style": {"description": (style_desc or {}).get("writing_style", ""), "metrics": style},
            "most_engaged_posts": [p.public(reason="الأعلى تفاعلاً في العينة (إعجابات + إعادة نشر + ردود + اقتباسات)")
                                   for p in top_posts],
            "source_reliance": source_reliance(raw),
        },
        "focus_topic": focus,
        "unavailable_information": unavailable,
    }
    out = envelope("analyze_x_account", data, sample=sample, confidence=conf, limitations=limitations)
    if save:
        out["memory_id"] = await memory.save_analysis(
            "account", f"@{username}", data["executive_summary"][:400],
            {"topics": [{"title": t["title"], "share": t["share"]} for t in topics],
             "period": sample["period_covered"], "collected": len(raw)})
    return out
