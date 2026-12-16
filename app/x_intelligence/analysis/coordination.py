"""رصد أنماط النشاط المنسق المحتمل من المؤشرات العلنية.

المخرجات إجمالية (أعداد ونوافذ زمنية وأمثلة نصوص) ولا تسمّي حسابات بعينها:
هذه المؤشرات لا تثبت وجود حسابات آلية أو تنسيق متعمد.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from statistics import median

from ..models import Post, envelope, resolve_range, sample_info
from ..providers import get_provider
from ..textproc import dedupe_key, domain_of, normalize, tokens
from . import core

CAVEAT = ("هذه مؤشرات على أنماط علنية فقط. التشابه قد يكون طبيعياً (حملة معلنة، خبر عاجل، نسخ عفوي)، "
          "ولا تثبت المؤشرات وجود حسابات آلية أو تنسيق متعمد، ولا تصلح لاتهام حسابات محددة.")


def _window_minutes(posts: list[Post]) -> float | None:
    times = sorted(p.created_at for p in posts if p.created_at)
    if len(times) < 2:
        return None
    return (times[-1] - times[0]).total_seconds() / 60


def indicators(raw: list[Post]) -> dict:
    """يحسب المؤشرات من عينة خام (تشمل إعادات النشر)."""
    seen = {}
    for p in raw:
        seen.setdefault(p.id, p)
    posts = list(seen.values())
    non_rt = [p for p in posts if p.kind != "repost"]
    reposts = [p for p in posts if p.kind == "repost"]
    n = len(posts)
    out: list[dict] = []
    if n == 0:
        return {"indicators": [], "level": "غير محدد", "score": 0.0, "caveat": CAVEAT}

    # 1) نصوص متطابقة من حسابات مختلفة
    groups: dict[str, list[Post]] = defaultdict(list)
    for p in non_rt:
        key = dedupe_key(p.text)
        if len(key.split()) >= 4:
            groups[key].append(p)
    identical = []
    for members in groups.values():
        authors = {m.author_username for m in members}
        if len(authors) >= 3:
            identical.append((members, authors))
    identical.sort(key=lambda x: len(x[1]), reverse=True)
    covered = sum(len(m) for m, _ in identical)
    s1 = min(1.0, covered / max(1, len(non_rt)) / 0.25)
    out.append({
        "name": "تكرار النصوص المتطابقة",
        "strength": round(s1, 2),
        "summary": f"{len(identical)} نص مكرر حرفياً من 3 حسابات أو أكثر، تغطي {covered} من {len(non_rt)} منشور غير معاد النشر",
        "evidence": [{
            "text": m[0].text[:200], "copies": len(m), "distinct_accounts": len(a),
            "window_minutes": round(w, 1) if (w := _window_minutes(m)) is not None else None,
        } for m, a in identical[:5]],
    })

    # 2) روابط متطابقة خلال فترات متقاربة
    by_url: dict[str, list[Post]] = defaultdict(list)
    for p in non_rt:
        for u in set(p.urls):
            if domain_of(u) not in ("x.com", "twitter.com", "t.co", ""):
                by_url[u].append(p)
    link_hits = []
    for u, members in by_url.items():
        authors = {m.author_username for m in members}
        w = _window_minutes(members)
        if len(authors) >= 4 and w is not None and w <= 60:
            link_hits.append((u, len(members), len(authors), w))
    link_hits.sort(key=lambda x: x[2], reverse=True)
    s2 = min(1.0, sum(h[1] for h in link_hits) / max(1, len(non_rt)) / 0.2)
    out.append({
        "name": "روابط متطابقة في فترات متقاربة",
        "strength": round(s2, 2),
        "summary": f"{len(link_hits)} رابط شاركه 4 حسابات أو أكثر خلال ساعة واحدة",
        "evidence": [{"url": u, "shares": c, "distinct_accounts": a, "window_minutes": round(w, 1)}
                     for u, c, a, w in link_hits[:5]],
    })

    # 3) تشابه التوقيتات: اندفاعات نشر حادة
    dated = sorted(p.created_at for p in posts if p.created_at)
    s3, burst = 0.0, {}
    if len(dated) >= 20:
        per_min: Counter = Counter(d.replace(second=0, microsecond=0) for d in dated)
        counts = list(per_min.values())
        med = median(counts)
        peak_t, peak_c = max(per_min.items(), key=lambda x: x[1])
        ratio = peak_c / med if med else float(peak_c)
        s3 = min(1.0, max(0.0, (ratio - 3) / 12)) if peak_c >= 8 else 0.0
        burst = {"peak_minute": peak_t.isoformat(), "posts_in_peak_minute": peak_c,
                 "median_per_active_minute": med, "peak_to_median_ratio": round(ratio, 1)}
    out.append({
        "name": "تشابه التوقيتات (اندفاعات النشر)",
        "strength": round(s3, 2),
        "summary": ("ذروة نشر حادة مقارنة بالوتيرة المعتادة" if s3 > 0.3 else "لا اندفاعات غير معتادة في التوقيت")
        if burst else "العينة أصغر من أن تُقاس فيها اندفاعات التوقيت",
        "evidence": [burst] if burst else [],
    })

    # 4) إعادة نشر مكثفة للمحتوى نفسه
    rt_share = len(reposts) / n
    by_ref: Counter = Counter(p.referenced_id or dedupe_key(p.text) for p in reposts)
    top = by_ref.most_common(3)
    top_share = (sum(c for _, c in top) / len(reposts)) if reposts else 0.0
    s4 = min(1.0, max(0.0, (rt_share - 0.6) / 0.35)) * (0.5 + 0.5 * top_share) if len(reposts) >= 10 else 0.0
    out.append({
        "name": "إعادة نشر مكثفة للمحتوى نفسه",
        "strength": round(s4, 2),
        "summary": f"إعادات النشر {rt_share:.0%} من العينة، وأعلى 3 منشورات تستحوذ على {top_share:.0%} منها",
        "evidence": [{"repost_share": round(rt_share, 3), "top3_concentration": round(top_share, 3),
                      "reposts": len(reposts)}],
    })

    # 5) تكرار مجموعات الوسوم والعبارات نفسها
    tagsets: Counter = Counter()
    for p in non_rt:
        ts = tuple(sorted({normalize(h) for h in p.hashtags}))
        if len(ts) >= 3:
            tagsets[ts] += 1
    rep_sets = [(ts, c) for ts, c in tagsets.most_common(5) if c >= 5]
    phrases: Counter = Counter()
    for p in non_rt:
        toks = tokens(p.text)
        phrases.update({" ".join(toks[i:i + 4]) for i in range(len(toks) - 3)})
    rep_phr = [(ph, c) for ph, c in phrases.most_common(5) if c >= max(5, 0.05 * len(non_rt))]
    s5 = min(1.0, (sum(c for _, c in rep_sets) / max(1, len(non_rt))) / 0.3)
    out.append({
        "name": "تكرار مجموعات الوسوم والعبارات",
        "strength": round(s5, 2),
        "summary": f"{len(rep_sets)} مجموعة وسوم متطابقة متكررة، و{len(rep_phr)} عبارة رباعية متكررة",
        "evidence": [{"hashtag_set": ["#" + t for t in ts], "posts": c} for ts, c in rep_sets]
        + [{"phrase": ph, "posts": c} for ph, c in rep_phr],
    })

    score = round(0.35 * s1 + 0.2 * s2 + 0.15 * s3 + 0.15 * s4 + 0.15 * s5, 2)
    level = "مرتفع" if score >= 0.5 else "متوسط" if score >= 0.25 else "منخفض"
    return {
        "indicators": out, "score": score,
        "level": level,
        "level_meaning": f"مستوى المؤشرات العلنية للنشاط المتشابه: {level}",
        "method": "0.35×النصوص المتطابقة + 0.20×الروابط + 0.15×التوقيت + 0.15×إعادة النشر + 0.15×الوسوم والعبارات",
        "caveat": CAVEAT,
    }


async def detect_coordination_patterns(query: str, max_posts: int = 500, since: str | None = None,
                                       until: str | None = None) -> dict:
    start, end = resolve_range(since, until, 7)
    provider = get_provider()
    raw = await provider.search_posts(query, max_posts, start, end)
    result = indicators(raw)
    result["query"] = query
    limitations = [
        "النتائج مبنية على عينة وليست كل المنشورات",
        "لا تُعرض أسماء الحسابات: المؤشرات إجمالية ولا تكفي لاتهام حساب بعينه",
        CAVEAT,
    ] + provider.notes
    return envelope("detect_coordination_patterns", result,
                    sample=sample_info(raw, requested=max_posts, start=start, end=end, provider=provider.name),
                    confidence={"score": round(min(1.0, len(raw) / 300), 2),
                                "method": "كفاية حجم العينة فقط (عدد المنشورات ÷ 300)؛ المؤشرات نفسها وصفية"},
                    limitations=limitations)
