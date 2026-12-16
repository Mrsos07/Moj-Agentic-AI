"""محرك المراقبة والتغيرات: مقارنة فترتين لهاشتاق أو لمحتوى حساب، وتنبيهات عند تغير مهم قابل للتفسير.

المقارنة تجمّع منشورات الفترتين معاً دلالياً ثم تقيس حصة كل موضوع في كل فترة،
فيظهر الموضوع الجديد والمختفي والمتصاعد والمتراجع على مقياس واحد.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from .. import memory
from ..models import Post, XIError, envelope, now_utc, parse_time, resolve_range, sample_info
from ..providers import get_provider
from . import core
from .account import username_from
from .hashtag import norm_hashtag

NOTE_VOLUME = "ارتفاع حجم النشر وحده ليس دليلاً على تضليل أو تنسيق؛ قد يكون سببه حدثاً أو خبراً"


def _days(start: datetime, end: datetime) -> float:
    return max((end - start).total_seconds() / 86400, 1 / 24)


async def compare_sets(a: list[Post], b: list[Post], label: str, drop: set[str],
                       range_a: tuple[datetime, datetime], range_b: tuple[datetime, datetime],
                       spam_filter: bool = True) -> dict:
    pa, pb = core.prepare(a, drop, spam_filter), core.prepare(b, drop, spam_filter)
    posts = pa.posts + pb.posts
    in_a = {p.id for p in pa.posts}
    copies = {**pb.copies, **pa.copies}
    vol_a = sum(pa.copies.get(p.id, 1) for p in pa.posts) + len(pa.reposts)
    vol_b = sum(pb.copies.get(p.id, 1) for p in pb.posts) + len(pb.reposts)
    rate_a, rate_b = vol_a / _days(*range_a), vol_b / _days(*range_b)
    ratio = (rate_b / rate_a) if rate_a else None
    volume = {
        "period_a": {"posts": vol_a, "per_day": round(rate_a, 1)},
        "period_b": {"posts": vol_b, "per_day": round(rate_b, 1)},
        "ratio_b_to_a": round(ratio, 2) if ratio is not None else None,
        "change": ("ظهور جديد" if ratio is None and vol_b else "لا بيانات" if ratio is None
                   else "ارتفاع" if ratio >= 1.5 else "انخفاض" if ratio <= 0.67 else "مستقر"),
        "note": NOTE_VOLUME,
    }
    base = {"volume": volume, "cleaning": {"period_a": pa.stats, "period_b": pb.stats}}
    if len(pa.posts) < 3 and len(pb.posts) < 3 or len(posts) < 8:
        return {**base, "insufficient": True, "topics": [], "summary": "العينة غير كافية لمقارنة المواضيع"}
    cl = await core.cluster_posts(posts, drop)
    core.topic_keywords(cl, posts, drop)
    core.score_topics(cl, posts, copies)
    llm_used = await core.label_topics(cl, posts, f"مقارنة فترتين: {label}")
    n_a, n_b = max(1, len(pa.posts)), max(1, len(pb.posts))
    topics, new, gone, surged = [], [], [], []
    for t in cl.topics:
        if t.is_misc:
            continue
        ca = sum(1 for i in t.members if posts[i].id in in_a)
        cb = len(t.members) - ca
        sa, sb = ca / n_a, cb / n_b
        if sa < 0.02 and sb >= 0.08 and cb >= 3:
            status = "موضوع جديد"
            new.append(t.title)
        elif sb < 0.02 and sa >= 0.08 and ca >= 3:
            status = "اختفى"
            gone.append(t.title)
        elif sa and sb / sa >= 4 and sb >= 0.15 and cb >= 5:
            status = "تصاعد حاد"          # كان هامشياً ثم صار من المواضيع البارزة
            surged.append(t.title)
        elif sa and sb / sa >= 1.5:
            status = "تصاعد"
        elif sa and sb / sa <= 0.67:
            status = "تراجع"
        else:
            status = "مستقر"
        examples = [p.public(reason=r) for p, r in core.representatives(t, cl, posts, k=2)]
        topics.append({"title": t.title, "description": t.description, "keywords": t.keywords,
                       "share_a": round(sa, 3), "share_b": round(sb, 3), "posts_a": ca, "posts_b": cb,
                       "status": status, "examples": examples})
    main_a = max(topics, key=lambda x: x["share_a"], default=None)
    main_b = max(topics, key=lambda x: x["share_b"], default=None)
    shifted = bool(main_a and main_b and main_a["title"] != main_b["title"]
                   and len(pa.posts) >= 5 and len(pb.posts) >= 5)
    parts = [f"حجم النشر: {volume['change']}"
             + (f" (×{volume['ratio_b_to_a']})" if volume["ratio_b_to_a"] is not None else "")]
    if new:
        parts.append("مواضيع جديدة: " + "، ".join(new))
    if surged:
        parts.append("مواضيع تصاعدت بحدة: " + "، ".join(surged))
    if gone:
        parts.append("مواضيع اختفت: " + "، ".join(gone))
    if shifted:
        parts.append(f"تحوّل الموضوع الغالب من «{main_a['title']}» إلى «{main_b['title']}»")
    if len(parts) == 1:
        parts.append("لا تغير واضح في المواضيع")
    tl = core.timeline(posts, weights=copies)
    return {**base, "insufficient": False, "topics": topics,
            "main_topic_a": main_a["title"] if main_a else None,
            "main_topic_b": main_b["title"] if main_b else None,
            "discussion_shifted": shifted, "new_topics": new, "surged_topics": surged, "vanished_topics": gone,
            "summary": "؛ ".join(parts),
            "confidence": core.confidence(len(posts), tl, cl.silhouette, cl.backend, llm_used),
            "backend": cl.backend}


def _ranges(a_since, a_until, b_since, b_until):
    ra = resolve_range(a_since, a_until, 7)
    rb = resolve_range(b_since, b_until, 7)
    if ra[0] > rb[0]:
        raise XIError("invalid_range", "الفترة (أ) يجب أن تكون الأقدم والفترة (ب) الأحدث")
    return ra, rb


async def compare_hashtag_periods(hashtag: str, period_a_since: str, period_a_until: str,
                                  period_b_since: str, period_b_until: str, max_posts: int = 400,
                                  save: bool = True) -> dict:
    tag = norm_hashtag(hashtag)
    ra, rb = _ranges(period_a_since, period_a_until, period_b_since, period_b_until)
    provider = get_provider()
    a = await provider.search_posts(tag, max_posts, *ra)
    b = await provider.search_posts(tag, max_posts, *rb)
    res = await compare_sets(a, b, tag, core.tag_set(tag), ra, rb)
    sample = {"provider": provider.name,
              "period_a": sample_info(a, requested=max_posts, start=ra[0], end=ra[1], provider=provider.name),
              "period_b": sample_info(b, requested=max_posts, start=rb[0], end=rb[1], provider=provider.name)}
    limitations = ["المقارنة بين عينتين وليست بين كل المنشورات؛ اختلاف حجم العينة يؤثر على دقة الحصص",
                   NOTE_VOLUME] + provider.notes
    conf = res.pop("confidence", {"score": 0.0, "level": "منخفضة", "method": "عينة غير كافية"})
    out = envelope("compare_hashtag_periods", {"hashtag": tag, **res}, sample=sample, confidence=conf,
                   limitations=limitations)
    if save and not res.get("insufficient"):
        out["memory_id"] = await memory.save_analysis("comparison", tag, res["summary"], {
            "period_a": sample["period_a"]["period_requested"], "period_b": sample["period_b"]["period_requested"],
            "summary": res["summary"], "volume": res["volume"],
            "topics": [{k: t[k] for k in ("title", "share_a", "share_b", "status")} for t in res["topics"]]})
    return out


async def compare_account_content(account: str, period_a_since: str, period_a_until: str,
                                  period_b_since: str, period_b_until: str, max_posts: int = 300,
                                  include_replies: bool = True, save: bool = True) -> dict:
    username = username_from(account)
    ra, rb = _ranges(period_a_since, period_a_until, period_b_since, period_b_until)
    kinds = {"original", "quote"} | ({"reply"} if include_replies else set())
    provider = get_provider()
    a = await provider.get_user_posts(username, max_posts, ra[0], ra[1], kinds)
    b = await provider.get_user_posts(username, max_posts, rb[0], rb[1], kinds)
    res = await compare_sets(a, b, f"محتوى الحساب @{username}", set(), ra, rb, spam_filter=False)
    from .account import source_reliance, style_stats
    res["style_change"] = {"period_a": style_stats(a), "period_b": style_stats(b)}
    res["source_reliance_change"] = {"period_a": source_reliance(a)["share"], "period_b": source_reliance(b)["share"]}
    sample = {"provider": provider.name,
              "period_a": sample_info(a, requested=max_posts, start=ra[0], end=ra[1], provider=provider.name),
              "period_b": sample_info(b, requested=max_posts, start=rb[0], end=rb[1], provider=provider.name)}
    conf = res.pop("confidence", {"score": 0.0, "level": "منخفضة", "method": "عينة غير كافية"})
    out = envelope("compare_account_content", {"account": f"@{username}", **res}, sample=sample, confidence=conf,
                   limitations=["المقارنة تصف تغير المواضيع المنشورة فقط، ولا تفسّر أسبابه ولا تستنتج تغير موقف أو انتماء",
                                "المقارنة بين عينتين وقد لا تشمل كل منشورات الفترتين"] + provider.notes)
    if save and not res.get("insufficient"):
        out["memory_id"] = await memory.save_analysis("comparison", f"@{username}", res["summary"], {
            "summary": res["summary"], "volume": res["volume"],
            "topics": [{k: t[k] for k in ("title", "share_a", "share_b", "status")} for t in res["topics"]]})
    return out


async def run_check(tag: str, config: dict, as_of: datetime | None = None) -> dict:
    """فحص واحد: النافذة الحالية مقابل النافذة التي قبلها. يسجّل التنبيهات ويعيد النتيجة."""
    window = timedelta(hours=config.get("window_hours", 24))
    end = as_of or now_utc()
    rb = (end - window, end)
    ra = (end - 2 * window, end - window)
    provider = get_provider()
    limit = config.get("max_posts", 300)
    a = await provider.search_posts(tag, limit, *ra)
    b = await provider.search_posts(tag, limit, *rb)
    res = await compare_sets(a, b, tag, core.tag_set(tag), ra, rb)
    alerts = []
    ratio = res["volume"]["ratio_b_to_a"]
    threshold = config.get("volume_ratio_alert", 2.0)
    min_posts = config.get("min_posts_for_alert", 20)
    rising = [t["title"] for t in res.get("topics", []) if t["status"] in ("تصاعد", "تصاعد حاد", "موضوع جديد")]
    if ratio is not None and ratio >= threshold and res["volume"]["period_b"]["posts"] >= min_posts:
        why = f" أبرز ما ارتفع: {'، '.join(rising[:3])}." if rising else " لم يتضح موضوع محدد وراء الارتفاع."
        alerts.append(("volume_spike", f"ارتفع حجم النشر في {tag} إلى ×{ratio} مقارنة بالنافذة السابقة.{why} {NOTE_VOLUME}"))
    for title in res.get("new_topics", []):
        alerts.append(("new_topic", f"ظهرت قضية جديدة في {tag}: «{title}»"))
    for title in res.get("surged_topics", []):
        t = next(x for x in res["topics"] if x["title"] == title)
        alerts.append(("topic_surge", f"تصاعدت قضية في {tag} بحدة: «{title}» "
                                      f"(من {t['share_a']:.0%} إلى {t['share_b']:.0%} من النقاش)"))
    if res.get("discussion_shifted"):
        alerts.append(("topic_shift", f"تحوّل النقاش في {tag} من «{res['main_topic_a']}» إلى «{res['main_topic_b']}»"))
    saved = []
    for kind, message in alerts:
        aid = memory.alert_add(tag, kind, message, {
            "window": {"from": rb[0].isoformat(), "to": rb[1].isoformat()}, "volume": res["volume"],
            "topics": [{k: t[k] for k in ("title", "share_a", "share_b", "status")} for t in res.get("topics", [])]})
        saved.append({"id": aid, "kind": kind, "message": message})
    baseline = {"checked_at": end.isoformat(), "volume": res["volume"], "summary": res["summary"],
                "main_topic": res.get("main_topic_b")}
    memory.monitor_upsert(tag, config, baseline)
    return {"result": res, "alerts": saved, "windows": {"previous": [x.isoformat() for x in ra],
                                                        "current": [x.isoformat() for x in rb]},
            "samples": (a, b), "provider": provider}


async def monitor_hashtag(hashtag: str | None = None, action: str = "check", window_hours: int = 24,
                          volume_ratio_alert: float = 2.0, max_posts: int = 300, as_of: str | None = None) -> dict:
    action = (action or "check").lower()
    if action not in ("start", "check", "stop", "list", "alerts"):
        raise XIError("invalid_input", "action يجب أن يكون: start | check | stop | list | alerts")
    if action == "list":
        return envelope("monitor_hashtag", {"monitors": memory.monitor_list(active_only=False)})
    if action == "alerts":
        tag = norm_hashtag(hashtag) if hashtag else None
        return envelope("monitor_hashtag", {"alerts": memory.alert_list(tag)})
    tag = norm_hashtag(hashtag or "")
    if action == "stop":
        return envelope("monitor_hashtag", {"hashtag": tag, "stopped": memory.monitor_stop(tag)})
    existing = memory.monitor_get(tag)
    config = {"window_hours": max(1, min(168, window_hours)), "volume_ratio_alert": max(1.2, volume_ratio_alert),
              "max_posts": max(50, min(1500, max_posts)), "min_posts_for_alert": 20}
    if action == "check" and existing:
        config = {**existing["config"]}
    if action == "start" or not existing:
        memory.monitor_upsert(tag, config)
    chk = await run_check(tag, config, parse_time(as_of))
    res = chk["result"]
    a, b = chk["samples"]
    conf = res.pop("confidence", {"score": 0.0, "level": "منخفضة", "method": "عينة غير كافية"})
    return envelope("monitor_hashtag", {
        "hashtag": tag, "action": action, "monitor_active": True, "config": config,
        "windows": chk["windows"], "alerts_raised": chk["alerts"],
        "summary": res["summary"], "volume": res["volume"], "topics": res.get("topics", []),
        "previous_check": existing["baseline"] if existing else None,
        "scheduling_note": "كل استدعاء check يجري فحصاً واحداً. للفحص الدوري شغّل خادم الواجهة "
                           "(python -m x_intelligence.api) فهو يفحص الهاشتاقات المراقبة تلقائياً كل ساعة",
    }, sample={"provider": chk["provider"].name, "previous_window_posts": len(a), "current_window_posts": len(b)},
        confidence=conf, limitations=[NOTE_VOLUME, "التنبيه يصدر عند تغير قابل للتفسير فقط، ولا يعني وجود تضليل"]
        + chk["provider"].notes)
