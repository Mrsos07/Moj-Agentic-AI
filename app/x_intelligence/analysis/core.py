"""اللبنات المشتركة: تنظيف العينة، التجميع الدلالي، اختيار المنشورات الممثِّلة، الخط الزمني، الثقة."""
from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import numpy as np
from sklearn.cluster import KMeans
from sklearn.metrics import silhouette_score

from ..ai import embeddings, llm
from ..models import Post
from ..textproc import clean_for_embedding, dedupe_key, domain_of, normalize, tokens

# ------------------------------------------------------------------ تنظيف العينة


@dataclass
class Prepared:
    posts: list[Post]                       # منشورات فريدة صالحة للتحليل (أصلية وردود واقتباسات)
    reposts: list[Post]                     # إعادات النشر مفصولة
    copies: dict[str, int]                  # id -> عدد النسخ المتطابقة التي يمثلها
    stats: dict = field(default_factory=dict)
    dup_groups: list[list[Post]] = field(default_factory=list)   # مجموعات النصوص المتطابقة (للتنسيق)
    spam: list[Post] = field(default_factory=list)


def prepare(raw: list[Post], drop_tags: set[str] | None = None, spam_filter: bool = True) -> Prepared:
    """إزالة التكرار والسبام وفصل إعادة النشر عن المنشورات الأصلية.

    spam_filter=False عند تحليل حساب واحد: تكرار الحساب لنصه ليس سبام في هذا السياق."""
    seen: dict[str, Post] = {}
    for p in raw:
        seen.setdefault(p.id, p)
    unique = list(seen.values())
    reposts = [p for p in unique if p.kind == "repost"]
    rest = [p for p in unique if p.kind != "repost"]

    # سبام: حشو هاشتاقات بلا مضمون، أو حساب واحد يكرر النص نفسه
    spam: list[Post] = []
    by_author_key: dict[tuple[str, str], int] = Counter()
    for p in rest:
        by_author_key[(p.author_username, dedupe_key(p.text))] += 1
    kept: list[Post] = []
    for p in rest:
        toks = tokens(p.text, drop_tags)
        tag_stuffing = len(p.hashtags) >= 6 and len(toks) < len(p.hashtags)
        self_repeat = by_author_key[(p.author_username, dedupe_key(p.text))] >= 3
        empty = len(toks) < 2
        if empty or (spam_filter and (tag_stuffing or self_repeat)):
            spam.append(p)
        else:
            kept.append(p)

    # نصوص متطابقة من حسابات مختلفة: يبقى أقدمها ممثلاً ويُسجَّل عدد النسخ
    groups: dict[str, list[Post]] = defaultdict(list)
    for p in kept:
        groups[dedupe_key(p.text)].append(p)
    posts, copies, dup_groups = [], {}, []
    for members in groups.values():
        members.sort(key=lambda p: (p.created_at is None, p.created_at))
        posts.append(members[0])
        copies[members[0].id] = len(members)
        if len(members) >= 2:
            dup_groups.append(members)
    stats = {
        "raw": len(raw),
        "unique_ids": len(unique),
        "reposts_separated": len(reposts),
        "spam_removed": len(spam),
        "near_duplicates_merged": sum(len(g) - 1 for g in dup_groups),
        "analyzed": len(posts),
    }
    return Prepared(posts=posts, reposts=reposts, copies=copies, stats=stats, dup_groups=dup_groups, spam=spam)


# ------------------------------------------------------------------ التجميع الدلالي


@dataclass
class Topic:
    idx: int
    members: list[int]                      # فهارس داخل قائمة المنشورات
    centroid: np.ndarray
    keywords: list[str] = field(default_factory=list)
    title: str = ""
    description: str = ""
    score: float = 0.0
    share: float = 0.0
    author_diversity: float = 0.0
    persistence: float = 0.0
    is_misc: bool = False


@dataclass
class Clustering:
    topics: list[Topic]
    vectors: np.ndarray
    backend: str
    silhouette: float
    k_tried: list[int]


def _merge_threshold(backend: str) -> float:
    # التضمين الدلالي يعطي تشابهاً أعلى بين المواضيع القريبة من التضمين المعجمي
    return 0.86 if backend.startswith("semantic") else 0.55


def _adaptive_threshold(cents: list[np.ndarray], default: float) -> float:
    """عتبة دمج مستمدة من البيانات: إذا انقسمت تشابهات المراكز إلى فئتين بينهما فجوة واضحة
    (مجموعات من الموضوع نفسه مقابل مواضيع مختلفة) تُوضع العتبة في منتصف الفجوة، وإلا تُستخدم العتبة الافتراضية."""
    if len(cents) < 3:
        return default
    sims = np.array(sorted(float(np.dot(cents[i], cents[j]))
                           for i in range(len(cents)) for j in range(i + 1, len(cents))))
    # تقسيم أوتسو: الحد الذي يعظّم التباين بين الفئتين
    best_var, cut, lo_mean, hi_mean = 0.0, None, 0.0, 0.0
    for i in range(1, len(sims)):
        lo, hi = sims[:i], sims[i:]
        var = len(lo) * len(hi) * (hi.mean() - lo.mean()) ** 2
        if var > best_var:
            best_var, cut, lo_mean, hi_mean = var, (sims[i - 1] + sims[i]) / 2, lo.mean(), hi.mean()
    # نقبل التقسيم فقط إذا كانت الفئتان متباعدتين فعلاً، وإلا فالمجموعات مواضيع مستقلة
    if cut is None or hi_mean - lo_mean < 0.12 or (sims > cut).all() or (sims < cut).all():
        return default
    within_hi = sims[sims > cut].std() if (sims > cut).sum() > 1 else 0.0
    if hi_mean - lo_mean < 2.0 * max(within_hi, sims[sims <= cut].std(), 1e-6):
        return default
    return float(min(default, cut))


async def cluster_posts(posts: list[Post], drop_tags: set[str] | None = None, max_k: int = 10) -> Clustering:
    """تضمين ثم KMeans مع اختيار عدد المجموعات بمعامل silhouette، ثم دمج المجموعات المتشابهة."""
    texts = [clean_for_embedding(p.text, drop_tags) for p in posts]
    vectors, backend = await embeddings.embed(texts)
    n = len(posts)
    if n < 8:
        topic = Topic(idx=0, members=list(range(n)), centroid=_centroid(vectors, list(range(n))) if n else np.zeros(1))
        return Clustering([topic] if n else [], vectors, backend, 0.0, [])

    best_labels, best_sil, tried = None, -1.0, []
    upper = min(max_k, max(2, n // 6))
    for k in range(2, upper + 1):
        km = KMeans(n_clusters=k, n_init=5, random_state=42)
        labels = km.fit_predict(vectors)
        if len(set(labels)) < 2:
            continue
        sil = float(silhouette_score(vectors, labels, metric="cosine",
                                     sample_size=min(n, 1500), random_state=42))
        tried.append(k)
        if sil > best_sil + 0.005:   # نفضّل العدد الأصغر عند التقارب
            best_sil, best_labels = sil, labels
    floor = 0.04 if backend.startswith("semantic") else 0.015
    if best_labels is None or best_sil < floor:
        topic = Topic(idx=0, members=list(range(n)), centroid=_centroid(vectors, list(range(n))))
        return Clustering([topic], vectors, backend, max(best_sil, 0.0), tried)

    groups: dict[int, list[int]] = defaultdict(list)
    for i, lab in enumerate(best_labels):
        groups[int(lab)].append(i)
    clusters = list(groups.values())

    # دمج المجموعات الدلالية المتشابهة
    threshold = _adaptive_threshold([_centroid(vectors, c) for c in clusters], _merge_threshold(backend))
    merged = True
    while merged and len(clusters) > 1:
        merged = False
        cents = [_centroid(vectors, c) for c in clusters]
        best = (threshold, -1, -1)
        for i in range(len(clusters)):
            for j in range(i + 1, len(clusters)):
                sim = float(np.dot(cents[i], cents[j]))
                if sim > best[0]:
                    best = (sim, i, j)
        if best[1] >= 0:
            i, j = best[1], best[2]
            clusters[i] = clusters[i] + clusters[j]
            del clusters[j]
            merged = True

    # المجموعات الصغيرة جداً تُجمع في «متفرقات»
    min_size = max(3, int(0.02 * n))
    main = [c for c in clusters if len(c) >= min_size]
    misc = [i for c in clusters if len(c) < min_size for i in c]
    if not main:
        main, misc = [list(range(n))], []
    topics = [Topic(idx=i, members=c, centroid=_centroid(vectors, c)) for i, c in enumerate(main)]
    if misc:
        topics.append(Topic(idx=len(topics), members=misc, centroid=_centroid(vectors, misc), is_misc=True))
    return Clustering(topics, vectors, backend, best_sil, tried)


def _centroid(vectors: np.ndarray, members: list[int]) -> np.ndarray:
    c = vectors[members].mean(axis=0)
    norm = np.linalg.norm(c)
    return c / norm if norm else c


def score_topics(cl: Clustering, posts: list[Post], copies: dict[str, int], n_buckets: int = 8) -> None:
    """الحضور = حجم النقاش × تنوع المشاركين × الاستمرار الزمني. لا يدخل فيه عدد الإعجابات."""
    total = sum(copies.get(p.id, 1) for p in posts) or 1
    times = [p.created_at for p in posts if p.created_at]
    lo, hi = (min(times), max(times)) if times else (None, None)
    span = (hi - lo) / n_buckets if lo and hi and hi > lo else None
    for t in cl.topics:
        members = [posts[i] for i in t.members]
        volume = sum(copies.get(p.id, 1) for p in members)
        t.share = volume / total
        authors = {p.author_username for p in members if p.author_username}
        t.author_diversity = len(authors) / max(1, len(members))
        if span:
            hit = {min(n_buckets - 1, int((p.created_at - lo) / span)) for p in members if p.created_at}
            t.persistence = len(hit) / n_buckets
        else:
            t.persistence = 1.0 if members else 0.0
        t.score = t.share * (0.5 + 0.5 * t.author_diversity) * (0.5 + 0.5 * t.persistence)
        if t.is_misc:
            t.score *= 0.25
    cl.topics.sort(key=lambda t: t.score, reverse=True)
    for i, t in enumerate(cl.topics):
        t.idx = i


def topic_keywords(cl: Clustering, posts: list[Post], drop_tags: set[str] | None = None, n: int = 8) -> None:
    """كلمات مميِّزة لكل موضوع (c-TF-IDF): شائعة داخله ونادرة في غيره."""
    docs = [tokens(p.text, drop_tags) for p in posts]
    df_all: Counter = Counter()
    per_topic: list[Counter] = []
    for t in cl.topics:
        c: Counter = Counter()
        for i in t.members:
            c.update(set(docs[i]))
        per_topic.append(c)
        df_all.update(c.keys())
    n_topics = max(1, len(cl.topics))
    for t, c in zip(cl.topics, per_topic):
        size = max(1, len(t.members))
        scored = []
        for w, cnt in c.items():
            if cnt < 2 and size > 4:
                continue
            idf = math.log(1 + n_topics / df_all[w])
            scored.append((cnt / size * idf, w))
        scored.sort(reverse=True)
        t.keywords = [w for _, w in scored[:n]]


def representatives(t: Topic, cl: Clustering, posts: list[Post], k: int = 3) -> list[tuple[Post, str]]:
    """المنشورات الأكثر تمثيلاً: القرب من مركز الموضوع أولاً، ثم التنوع (MMR). التفاعل مرجّح ثانوي صغير فقط."""
    if not t.members:
        return []
    vecs = cl.vectors[t.members]
    central = vecs @ t.centroid
    eng = np.array([math.log1p(posts[i].engagement) for i in t.members])
    eng = eng / eng.max() if eng.max() > 0 else eng
    length_ok = np.array([1.0 if len(tokens(posts[i].text)) >= 4 else 0.6 for i in t.members])
    base = (0.85 * central + 0.15 * eng) * length_ok
    chosen: list[int] = []
    while len(chosen) < min(k, len(t.members)):
        best, best_val = -1, -1e9
        for j in range(len(t.members)):
            if j in chosen:
                continue
            penalty = max((float(vecs[j] @ vecs[c]) for c in chosen), default=0.0)
            val = 0.7 * base[j] - 0.3 * penalty
            if val > best_val:
                best, best_val = j, val
        chosen.append(best)
    out = []
    for rank, j in enumerate(chosen):
        p = posts[t.members[j]]
        if rank == 0:
            reason = f"الأقرب دلالياً إلى مركز الموضوع (تشابه {central[j]:.2f})"
        else:
            reason = f"يمثل زاوية مختلفة داخل الموضوع (تشابه مع المركز {central[j]:.2f})"
        out.append((p, reason))
    return out


# ------------------------------------------------------------------ التسمية بالنموذج


async def label_topics(cl: Clustering, posts: list[Post], context: str, max_topics: int = 8) -> bool:
    """عنوان ووصف لكل موضوع من النموذج اللغوي اعتماداً على منشوراته الممثِّلة. يعيد False إن لم يتوفر نموذج."""
    used_llm = False
    for t in cl.topics[:max_topics]:
        if t.is_misc:
            t.title, t.description = "متفرقات", "منشورات متفرقة لا تشكل موضوعاً واحداً واضحاً"
            continue
        reps = representatives(t, cl, posts, k=6)
        sample = "\n".join(f"- {p.text[:280]}" for p, _ in reps)
        obj = await llm.chat_json(
            f"السياق: {context}\n"
            f"هذه منشورات ممثِّلة لمجموعة واحدة من النقاش (عدد منشورات المجموعة {len(t.members)}):\n{sample}\n\n"
            f"كلمات مميزة للمجموعة: {', '.join(t.keywords)}\n\n"
            'أعد JSON بالشكل: {"title": "عنوان مختصر ودقيق للقضية (3-8 كلمات)", '
            '"description": "جملتان تشرحان ما يناقشه المشاركون ولماذا، دون تعميم يتجاوز هذه المنشورات"}',
            llm.RULES, max_tokens=400)
        if obj and obj.get("title"):
            t.title = str(obj["title"]).strip()
            t.description = str(obj.get("description", "")).strip()
            used_llm = True
        else:
            t.title = " / ".join(t.keywords[:4]) or "موضوع غير مسمى"
            t.description = "عنوان مستخرج آلياً من الكلمات المميزة (لم يتوفر نموذج لغوي للوصف)"
    for t in cl.topics[max_topics:]:
        t.title = t.title or (" / ".join(t.keywords[:4]) or "موضوع غير مسمى")
    return used_llm


# ------------------------------------------------------------------ الخط الزمني


def timeline(posts: list[Post], n_buckets: int = 8, weights: dict[str, int] | None = None) -> list[dict]:
    dated = [p for p in posts if p.created_at]
    if not dated:
        return []
    lo, hi = min(p.created_at for p in dated), max(p.created_at for p in dated)
    if hi <= lo:
        return [{"from": lo.isoformat(), "to": hi.isoformat(), "count": len(dated)}]
    span = (hi - lo) / n_buckets
    counts = [0] * n_buckets
    for p in dated:
        counts[min(n_buckets - 1, int((p.created_at - lo) / span))] += (weights or {}).get(p.id, 1)
    return [{"from": (lo + span * i).isoformat(), "to": (lo + span * (i + 1)).isoformat(), "count": c}
            for i, c in enumerate(counts)]


def topic_timeline(cl: Clustering, posts: list[Post], n_buckets: int = 8) -> dict:
    """حصة كل موضوع في كل شريحة زمنية، واكتشاف تحوّل الموضوع الغالب."""
    dated = [(i, p) for i, p in enumerate(posts) if p.created_at]
    if len(dated) < 8:
        return {"buckets": [], "shift_detected": False}
    lo, hi = min(p.created_at for _, p in dated), max(p.created_at for _, p in dated)
    if hi <= lo:
        return {"buckets": [], "shift_detected": False}
    span = (hi - lo) / n_buckets
    owner = {i: t.idx for t in cl.topics for i in t.members}
    grid = [Counter() for _ in range(n_buckets)]
    for i, p in dated:
        grid[min(n_buckets - 1, int((p.created_at - lo) / span))][owner.get(i, -1)] += 1
    titles = {t.idx: t.title for t in cl.topics}
    buckets = []
    for b, c in enumerate(grid):
        total = sum(c.values())
        dominant = c.most_common(1)[0][0] if c else None
        buckets.append({
            "from": (lo + span * b).isoformat(), "to": (lo + span * (b + 1)).isoformat(), "count": total,
            "dominant_topic": titles.get(dominant) if dominant is not None else None,
            "shares": {titles.get(k, "؟"): round(v / total, 3) for k, v in c.most_common()} if total else {},
        })
    half = n_buckets // 2
    first, second = Counter(), Counter()
    for c in grid[:half]:
        first.update(c)
    for c in grid[half:]:
        second.update(c)
    shift = bool(first and second and first.most_common(1)[0][0] != second.most_common(1)[0][0]
                 and sum(first.values()) >= 5 and sum(second.values()) >= 5)
    out = {"buckets": buckets, "shift_detected": shift}
    if shift:
        out["shift"] = {"from_topic": titles.get(first.most_common(1)[0][0]),
                        "to_topic": titles.get(second.most_common(1)[0][0]),
                        "note": "تغيّر الموضوع الغالب بين النصف الأول والنصف الثاني من الفترة"}
    return out


def growth(tl: list[dict]) -> dict:
    """نمو حجم النقاش: مقارنة النصف الثاني بالأول، وأعلى شريحة."""
    if len(tl) < 2:
        return {"trend": "غير كافٍ", "ratio": None}
    half = len(tl) // 2
    a, b = sum(x["count"] for x in tl[:half]), sum(x["count"] for x in tl[half:])
    ratio = (b / a) if a else None
    if ratio is None:
        trend = "ظهور جديد"
    elif ratio >= 1.5:
        trend = "متصاعد"
    elif ratio <= 0.67:
        trend = "متراجع"
    else:
        trend = "مستقر"
    peak = max(tl, key=lambda x: x["count"])
    return {"trend": trend, "second_half_to_first_ratio": round(ratio, 2) if ratio is not None else None,
            "peak": {"from": peak["from"], "to": peak["to"], "count": peak["count"]}}


def top_links(posts: list[Post], n: int = 10) -> dict:
    urls, domains = Counter(), Counter()
    for p in posts:
        for u in set(p.urls):
            d = domain_of(u)
            if not d or d in ("x.com", "twitter.com", "t.co", "pic.x.com", "pic.twitter.com"):
                continue
            urls[u] += 1
            domains[d] += 1
    return {"urls": [{"url": u, "shares": c} for u, c in urls.most_common(n)],
            "domains": [{"domain": d, "shares": c} for d, c in domains.most_common(n)]}


# ------------------------------------------------------------------ الثقة


def confidence(n_analyzed: int, tl: list[dict], silhouette: float, backend: str, llm_used: bool,
               target: int = 300) -> dict:
    """درجة ثقة مركّبة مع بيان مكوّناتها. ليست احتمالاً إحصائياً بل مؤشراً على كفاية الأدلة."""
    size = min(1.0, n_analyzed / target)
    coverage = (sum(1 for x in tl if x["count"] > 0) / len(tl)) if tl else 0.3
    separation = max(0.0, min(1.0, silhouette / (0.25 if backend.startswith("semantic") else 0.12)))
    method = (0.6 if backend.startswith("semantic") else 0.3) + (0.4 if llm_used else 0.0)
    score = 0.35 * size + 0.20 * coverage + 0.25 * separation + 0.20 * method
    level = "مرتفعة" if score >= 0.7 else "متوسطة" if score >= 0.45 else "منخفضة"
    return {
        "score": round(score, 2), "level": level,
        "method": "0.35×كفاية العينة + 0.20×التغطية الزمنية + 0.25×وضوح فصل المواضيع + 0.20×جودة أدوات التحليل",
        "components": {
            "sample_size": round(size, 2), "time_coverage": round(coverage, 2),
            "topic_separation": round(separation, 2), "method_quality": round(method, 2),
        },
        "embedding_backend": backend, "llm_used": llm_used,
    }


def ref_indices(value, n: int) -> list[int]:
    """يطبّع مراجع النموذج إلى فهارس صالحة: يقبل رقماً أو نصاً رقمياً أو قائمة منهما، ويتجاهل ما خرج عن المدى."""
    items = value if isinstance(value, list) else [value]
    out = []
    for v in items:
        if isinstance(v, bool):
            continue
        if isinstance(v, str) and v.strip().strip("[]").isdigit():
            v = int(v.strip().strip("[]"))
        if isinstance(v, int) and 0 <= v < n and v not in out:
            out.append(v)
    return out


def split_periods(posts: list[Post], parts: int = 2) -> list[list[Post]]:
    dated = sorted([p for p in posts if p.created_at], key=lambda p: p.created_at)
    if not dated:
        return [posts] + [[] for _ in range(parts - 1)]
    lo, hi = dated[0].created_at, dated[-1].created_at
    span = (hi - lo) / parts if hi > lo else timedelta(seconds=1)
    out: list[list[Post]] = [[] for _ in range(parts)]
    for p in dated:
        out[min(parts - 1, int((p.created_at - lo) / span))].append(p)
    return out


def tag_set(*tags: str) -> set[str]:
    return {normalize(t.lstrip("#")) for t in tags if t}


def fmt_period(start: datetime | None, end: datetime | None) -> str:
    f = lambda d: d.strftime("%Y-%m-%d %H:%M") if d else "؟"
    return f"{f(start)} → {f(end)} (UTC)"
