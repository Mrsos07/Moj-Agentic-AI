"""محرك تحليل الهاشتاقات: الموضوع الرئيسي من عينة موزعة زمنياً وتجميع دلالي، لا من أحدث المنشورات."""
from __future__ import annotations

from collections import Counter

from .. import memory
from ..ai import llm
from ..models import Post, XIError, envelope, resolve_range, sample_info
from ..providers import get_provider
from ..textproc import dedupe_key, is_question
from . import coordination, core

DEPTH = {"quick": 200, "standard": 500, "deep": 1500}


def norm_hashtag(hashtag: str) -> str:
    h = (hashtag or "").strip()
    if not h:
        raise XIError("invalid_input", "اسم الهاشتاق مطلوب")
    return h if h.startswith("#") else "#" + h.replace(" ", "_")


async def _classify(posts: list[Post], hashtag: str) -> dict | None:
    """تصنيف منشورات ممثِّلة: رأي / معلومة / ادعاء غير متحقق منه، مع استخراج الادعاءات والأسئلة."""
    if not posts:
        return None
    listing = "\n".join(f"[{i}] {p.text[:260]}" for i, p in enumerate(posts))
    return await llm.chat_json(
        f"منشورات من هاشتاق {hashtag}:\n{listing}\n\n"
        "صنّف كل منشور ثم استخرج الادعاءات والأسئلة. أعد JSON بالشكل:\n"
        '{"classes": [{"i": 0, "type": "رأي|معلومة|ادعاء غير متحقق منه|سؤال|أخرى"}], '
        '"claims": [{"claim": "ادعاء قابل للتحقق كما ورد", "from": [0]}], '
        '"questions": [{"question": "سؤال متكرر بصياغة جامعة", "from": [0]}]}\n'
        "المعلومة: خبر منسوب لمصدر أو واقعة محددة. الادعاء غير المتحقق منه: جزم بلا مصدر. "
        "لا تضف ادعاءات غير موجودة في النصوص.",
        llm.RULES, max_tokens=1500)


async def run_analysis(posts_raw: list[Post], label: str, drop_tags: set[str], *, top_n: int = 10,
                       use_llm: bool = True) -> dict:
    """التحليل الأساسي على عينة جاهزة. تُستخدم من الهاشتاق والمراقبة والمقارنة."""
    prep = core.prepare(posts_raw, drop_tags)
    posts = prep.posts
    if len(posts) < 5:
        return {"insufficient": True, "prep": prep}
    cl = await core.cluster_posts(posts, drop_tags)
    core.topic_keywords(cl, posts, drop_tags)
    core.score_topics(cl, posts, prep.copies)
    llm_used = await core.label_topics(cl, posts, f"تحليل النقاش حول {label}") if use_llm else False
    if not use_llm:
        for t in cl.topics:
            t.title = "متفرقات" if t.is_misc else (" / ".join(t.keywords[:4]) or "موضوع غير مسمى")

    real = [t for t in cl.topics if not t.is_misc]
    main = real[0] if real else cl.topics[0]
    subs = [t for t in cl.topics if t is not main]
    # هاشتاق متعدد المواضيع: الموضوع الثاني قريب في الحضور من الأول
    multi = len(real) >= 2 and real[1].score >= 0.6 * real[0].score

    # أهم المنشورات: حصة لكل موضوع بحسب حضوره، والاختيار بالتمثيل لا بالإعجابات
    top_n = max(5, min(15, top_n))
    quota = {}
    weights = [max(t.score, 1e-6) for t in cl.topics if not t.is_misc]
    total_w = sum(weights) or 1
    for t in real:
        quota[t.idx] = max(1, round(top_n * t.score / total_w))
    selected: list[dict] = []
    for t in real:
        for p, reason in core.representatives(t, cl, posts, k=quota[t.idx]):
            copies = prep.copies.get(p.id, 1)
            if copies > 1:
                reason += f"؛ ونصه تكرر {copies} مرة في العينة"
            selected.append(p.public(reason=reason, topic=t.title))
    selected = selected[:top_n]

    tl = core.timeline(posts, weights=prep.copies)
    ttl = core.topic_timeline(cl, posts)

    # الأسئلة والادعاءات والتصنيف
    rep_posts = [p for t in real[:5] for p, _ in core.representatives(t, cl, posts, k=5)]
    cls = await _classify(rep_posts, label) if use_llm else None
    claims, questions, mix = [], [], {}
    if cls:
        llm_used = True
        mix = dict(Counter(str(c.get("type", "أخرى")) for c in cls.get("classes", []) if isinstance(c, dict)))
        for c in cls.get("claims", []) or []:
            if not isinstance(c, dict) or not c.get("claim"):
                continue
            src = [rep_posts[i] for i in core.ref_indices(c.get("from"), len(rep_posts))]
            if src:  # لا نقبل ادعاء بلا منشور مصدر
                claims.append({"claim": c["claim"], "status": "غير متحقق منه (استُخرج من المنشورات)",
                               "sources": [{"url": p.url, "author": f"@{p.author_username}"} for p in src[:3]]})
        for q in cls.get("questions", []) or []:
            if not isinstance(q, dict) or not q.get("question"):
                continue
            src = [rep_posts[i] for i in core.ref_indices(q.get("from"), len(rep_posts))]
            if src:
                questions.append({"question": q["question"], "examples": [p.url for p in src[:3]]})
    if not questions:  # تراجع إحصائي: أكثر الأسئلة تكراراً نصاً
        qc: Counter = Counter()
        first: dict[str, Post] = {}
        for p in posts:
            if is_question(p.text):
                k = dedupe_key(p.text)
                qc[k] += prep.copies.get(p.id, 1)
                first.setdefault(k, p)
        questions = [{"question": first[k].text[:200], "occurrences": c, "examples": [first[k].url]}
                     for k, c in qc.most_common(5)]

    def topic_public(t) -> dict:
        return {
            "title": t.title, "description": t.description, "keywords": t.keywords,
            "posts": len(t.members), "share_of_discussion": round(t.share, 3),
            "participant_diversity": round(t.author_diversity, 2),
            "time_persistence": round(t.persistence, 2), "prominence_score": round(t.score, 3),
        }

    overview = None
    if use_llm and llm.available():
        overview = await llm.chat_json(
            f"النقاش حول {label}. المواضيع المكتشفة بترتيب الحضور:\n"
            + "\n".join(f"- {t.title} ({t.share:.0%}): {t.description}" for t in cl.topics[:6])
            + '\n\nأعد JSON: {"topic_title": "عنوان مختصر ودقيق للقضية الأساسية", '
              '"topic_description": "ملخص من 2-4 جمل يشرح ما يناقشه المشاركون ولماذا، اعتماداً على المواضيع أعلاه فقط"}',
            llm.RULES, max_tokens=500)
    return {
        "insufficient": False, "prep": prep, "clustering": cl, "posts": posts,
        "topic_title": (overview or {}).get("topic_title") or main.title,
        "topic_description": (overview or {}).get("topic_description") or main.description,
        "main_topic": topic_public(main),
        "sub_topics": [topic_public(t) for t in subs],
        "is_multi_topic": multi,
        "top_posts": selected,
        "timeline": tl, "topic_timeline": ttl, "growth": core.growth(tl),
        "claims": claims, "questions": questions, "content_mix": mix,
        "links": core.top_links(posts + prep.reposts),
        "confidence": core.confidence(len(posts), tl, cl.silhouette, cl.backend, llm_used),
        "llm_used": llm_used,
    }


async def analyze_hashtag(hashtag: str, max_posts: int | None = None, since: str | None = None,
                          until: str | None = None, depth: str = "standard", top_posts: int = 10,
                          save: bool = True, *, include_export: bool = False) -> dict:
    tag = norm_hashtag(hashtag)
    limit = max_posts or DEPTH.get(depth, 500)
    start, end = resolve_range(since, until, 7)
    provider = get_provider()
    raw = await provider.search_posts(tag, limit, start, end, buckets=8)
    drop = core.tag_set(tag)
    res = await run_analysis(raw, tag, drop, top_n=top_posts)
    prep = res["prep"]
    sample = sample_info(raw, requested=limit, start=start, end=end, provider=provider.name,
                         extra={"sampling": ("أحدث نتائج البحث المتاحة داخل الفترة" if provider.name == "legacy"
                                                else "عينة داخل الفترة المطلوبة"), "cleaning": prep.stats})
    limitations = [
        "النتائج تمثل العينة المجموعة فقط ولا تمثل جميع مستخدمي X ولا كل منشورات الهاشتاق",
        "ترتيب المواضيع مبني على حجم النقاش وتنوع المشاركين واستمراره، لا على عدد الإعجابات",
    ] + provider.notes
    export = {"sample_posts": [p.public() for p in raw]} if include_export else {}
    if res["insufficient"]:
        return envelope("analyze_hashtag", {
            **export, "hashtag": tag, "status": "العينة غير كافية للتحليل",
            "detail": f"بعد التنظيف بقي {len(prep.posts)} منشور (الحد الأدنى 5)",
        }, sample=sample, confidence={"score": 0.0, "level": "منخفضة", "method": "عينة غير كافية"},
            limitations=limitations)
    cl = res["clustering"]
    if cl.backend == "local-lexical":
        limitations.append("استُخدم تضمين معجمي محلي لعدم توفر نموذج تضمين دلالي؛ فصل المواضيع أقل دقة")
    if not res["llm_used"]:
        limitations.append("لم يتوفر نموذج لغوي؛ العناوين مستخرجة من الكلمات المميزة ولا يوجد تصنيف رأي/معلومة/ادعاء")
    coord = coordination.indicators(raw)
    data = {
        **export,
        "hashtag": tag,
        "topic_title": res["topic_title"],
        "topic_description": res["topic_description"],
        "main_topic": res["main_topic"],
        "sub_topics": res["sub_topics"],
        "is_multi_topic": res["is_multi_topic"],
        "top_posts": res["top_posts"],
        "topic_change_over_time": res["topic_timeline"],
        "volume_timeline": res["timeline"],
        "volume_growth": res["growth"],
        "circulating_claims": res["claims"],
        "frequent_questions": res["questions"],
        "content_mix": {"counts": res["content_mix"],
                        "note": "تصنيف المنشورات الممثِّلة فقط إلى رأي / معلومة / ادعاء غير متحقق منه"},
        "top_shared_links": res["links"],
        "coordination_signals": {"level": coord["level"], "score": coord["score"], "caveat": coord["caveat"],
                                 "indicators": [{"name": i["name"], "strength": i["strength"],
                                                 "summary": i["summary"]} for i in coord["indicators"]]},
    }
    out = envelope("analyze_hashtag", data, sample=sample, confidence=res["confidence"], limitations=limitations)
    if save:
        out["memory_id"] = await memory.save_analysis(
            "hashtag", tag, f"{res['topic_title']}: {res['topic_description']}", {
                "topic_title": res["topic_title"], "topic_description": res["topic_description"],
                "main_topic": res["main_topic"], "sub_topics": res["sub_topics"],
                "period": sample["period_requested"], "collected": len(raw),
                "volume_timeline": res["timeline"], "claims": res["claims"]})
    return out
