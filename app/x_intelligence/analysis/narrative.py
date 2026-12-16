"""محرك تحليل السرديات: الأفكار والادعاءات المتكررة حول موضوع، وكيف تتطور زمنياً.

تشابه الآراء لا يعني وجود حملة منظمة؛ السردية هنا وصف لفكرة متكررة في العينة لا أكثر.
"""
from __future__ import annotations

from .. import memory
from ..ai import llm
from ..models import envelope, resolve_range, sample_info
from ..providers import get_provider
from . import core


async def analyze_narrative(topic: str, max_posts: int = 500, since: str | None = None,
                            until: str | None = None, max_narratives: int = 6, save: bool = True) -> dict:
    start, end = resolve_range(since, until, 7)
    provider = get_provider()
    raw = await provider.search_posts(topic, max_posts, start, end)
    drop = core.tag_set(*[w for w in topic.split() if w.startswith("#")])
    prep = core.prepare(raw, drop)
    posts = prep.posts
    sample = sample_info(raw, requested=max_posts, start=start, end=end, provider=provider.name,
                         extra={"cleaning": prep.stats})
    limitations = [
        "السرديات مستخرجة من عينة ولا تمثل كل ما نُشر عن الموضوع",
        "تكرار فكرة بين مشاركين كثيرين لا يدل على حملة منظمة؛ قد يكون رأياً شائعاً",
        "«تاريخ أول ظهور» هو أقدم منشور في البيانات المتاحة، لا بالضرورة أول ظهور فعلي للفكرة",
    ] + provider.notes
    if len(posts) < 5:
        return envelope("analyze_narrative", {"topic": topic, "status": "العينة غير كافية", "narratives": []},
                        sample=sample, confidence={"score": 0.0, "level": "منخفضة", "method": "عينة غير كافية"},
                        limitations=limitations)
    cl = await core.cluster_posts(posts, drop, max_k=max(4, max_narratives + 2))
    core.topic_keywords(cl, posts, drop)
    core.score_topics(cl, posts, prep.copies)
    llm_used = False
    narratives = []
    for t in [x for x in cl.topics if not x.is_misc][:max_narratives]:
        members = [posts[i] for i in t.members]
        reps = core.representatives(t, cl, posts, k=6)
        dated = sorted((p for p in members if p.created_at), key=lambda p: p.created_at)
        obj = await llm.chat_json(
            f"الموضوع: {topic}\nمنشورات ممثِّلة لفكرة متكررة واحدة ({len(members)} منشور):\n"
            + "\n".join(f"[{i}] {p.text[:260]}" for i, (p, _) in enumerate(reps))
            + '\n\nأعد JSON: {"name": "اسم مختصر للسردية أو الفكرة المتكررة", '
              '"description": "وصف محايد للفكرة كما يعبّر عنها أصحابها", '
              '"claims": [{"claim": "ادعاء واقعي مرتبط بها", "from": [0]}], '
              '"supporting_evidence_in_posts": [{"note": "دليل أو مصدر استشهد به منشور", "from": [0]}], '
              '"opposing_evidence_in_posts": [{"note": "اعتراض أو نفي ورد في منشور", "from": [0]}]}\n'
              "اذكر فقط الأدلة والاعتراضات الواردة في هذه المنشورات. إن لم توجد فأعد قوائم فارغة.",
            llm.RULES, max_tokens=900)
        ref = lambda idxs: [reps[i][0].url for i in core.ref_indices(idxs, len(reps))]
        if obj and obj.get("name"):
            llm_used = True
            name, desc = str(obj["name"]), str(obj.get("description", ""))
            claims = [{"claim": c.get("claim", ""), "posts": ref(c.get("from")), "status": "غير متحقق منه"}
                      for c in obj.get("claims", []) or [] if isinstance(c, dict) and c.get("claim") and ref(c.get("from"))]
            sup = [{"note": e.get("note", ""), "posts": ref(e.get("from"))}
                   for e in obj.get("supporting_evidence_in_posts", []) or []
                   if isinstance(e, dict) and e.get("note") and ref(e.get("from"))]
            opp = [{"note": e.get("note", ""), "posts": ref(e.get("from"))}
                   for e in obj.get("opposing_evidence_in_posts", []) or []
                   if isinstance(e, dict) and e.get("note") and ref(e.get("from"))]
        else:
            name = " / ".join(t.keywords[:4]) or "فكرة غير مسماة"
            desc = "اسم مستخرج آلياً من الكلمات المميزة (لم يتوفر نموذج لغوي)"
            claims, sup, opp = [], [], []
        tl = core.timeline(members, n_buckets=6, weights=prep.copies)
        size_conf = min(1.0, len(members) / 40)
        narratives.append({
            "name": name, "description": desc,
            "posts_count": len(members),
            "share_of_sample": round(t.share, 3),
            "distinct_participants": len({p.author_username for p in members if p.author_username}),
            "first_seen_in_data": dated[0].created_at.isoformat() if dated else None,
            "first_seen_post": dated[0].url if dated else None,
            "last_seen_in_data": dated[-1].created_at.isoformat() if dated else None,
            "timeline": tl, "trend": core.growth(tl).get("trend"),
            "keywords": t.keywords,
            "related_claims": claims,
            "supporting_evidence": sup, "opposing_evidence": opp,
            "evidence_note": "الأدلة المذكورة هي ما ورد داخل منشورات العينة فقط؛ للتحقق الخارجي استخدم verify_public_claim",
            "representative_posts": [p.public(reason=r) for p, r in reps[:4]],
            "confidence": round(0.5 * size_conf + 0.3 * min(1.0, t.author_diversity * 1.2)
                                + (0.2 if obj else 0.0), 2),
        })
    tl_all = core.timeline(posts, weights=prep.copies)
    conf = core.confidence(len(posts), tl_all, cl.silhouette, cl.backend, llm_used)
    if cl.backend == "local-lexical":
        limitations.append("استُخدم تضمين معجمي محلي؛ فصل الأفكار المتقاربة أقل دقة")
    data = {"topic": topic, "narratives": narratives, "narratives_found": len(narratives),
            "interpretation_note": "السردية وصف لفكرة متكررة في العينة، وليست حكماً بصحتها أو بوجود جهة تقف خلفها"}
    out = envelope("analyze_narrative", data, sample=sample, confidence=conf, limitations=limitations)
    if save and narratives:
        out["memory_id"] = await memory.save_analysis(
            "narrative", topic, "؛ ".join(n["name"] for n in narratives)[:500],
            {"topic": topic, "period": sample["period_requested"],
             "narratives": [{k: n[k] for k in ("name", "description", "posts_count", "share_of_sample",
                                               "first_seen_in_data", "trend", "related_claims")}
                            for n in narratives]})
    return out
