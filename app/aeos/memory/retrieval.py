"""Hybrid memory retrieval over ALL of a scope's memories (no "last N rows" window).

Candidates come from two indexes and are fused with Reciprocal Rank Fusion:
- vector: Qdrant (filtered by the caller's authorized scopes and user), or — when Qdrant is unavailable —
  an exact cosine pass over the embeddings stored in PostgreSQL for those scopes;
- lexical: PostgreSQL full-text search (GIN index on ``to_tsvector('simple', content)``) with Arabic
  prefix variants.
The candidates are then re-read from PostgreSQL with the scope, status and TTL filters (the source of truth)
and ranked by relevance + RRF + importance + recency + usage + trust.
"""
from __future__ import annotations

import json
import logging
import math
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import bindparam, func, literal_column, or_

from . import provenance as P

logger = logging.getLogger("aeos.memory.retrieval")

RRF_K = 60
_PREFIXES = ("وال", "بال", "فال", "كال", "لل", "ال", "و", "ب", "ف", "ل", "ك")
_TOKEN = re.compile(r"[\w]+", re.UNICODE)
stats: Dict[str, int] = {"vector": 0, "pg_vector": 0, "lexical": 0, "scan": 0}


def cos(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b):
        return 0.0
    num = sum(x * y for x, y in zip(a, b))
    den = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return num / den if den else 0.0


def lexical(a: str, b: str) -> float:
    from app.aeos.employee.persona_templates import normalize_topic_words

    wa, wb = normalize_topic_words(a), normalize_topic_words(b)
    return len(wa & wb) / min(len(wa), len(wb)) if wa and wb else 0.0


def _stem(word: str) -> str:
    for p in _PREFIXES:
        if word.startswith(p) and len(word) - len(p) >= 3:
            return word[len(p):]
    return word


def tsquery(query: str, max_terms: int = 12) -> str:
    """OR-of-prefixes tsquery text built only from word characters (no tsquery syntax from the user)."""
    from app.aeos.employee.persona_templates import normalize_topic_words

    words = sorted(normalize_topic_words(query))[:max_terms]
    parts = []
    for w in words:
        w = "".join(_TOKEN.findall(w))
        stem = _stem(w)
        if len(stem) < 3:
            continue
        variants = {stem} | ({"ال" + stem, "وال" + stem, "بال" + stem, "لل" + stem} if re.search(r"[\u0600-\u06FF]", stem) else set())
        parts += [f"{v}:*" for v in sorted(variants)]
    return " | ".join(parts)


def _is_pg(db) -> bool:
    return db.get_bind().dialect.name == "postgresql"


def _scope_filter(model, scopes: Sequence[str], table: str):
    if table == "layer":
        ids = [s.split(":", 1)[1] for s in scopes if s.startswith("employee:")]
        return model.employee_id.in_(ids or [""])
    return model.scope.in_(list(scopes))


def _base(db, model, scopes, table, kinds, layers, now):
    q = db.query(model).filter(_scope_filter(model, scopes, table), P.active(model, now))
    if kinds and table == "agent":
        q = q.filter(model.kind.in_(list(kinds)))
    if layers and table == "layer":
        q = q.filter(model.layer.in_(list(layers)))
    return q


def _lexical_candidates(db, model, base, query: str, limit: int) -> List[int]:
    if _is_pg(db):
        tq = tsquery(query)
        if not tq:
            return []
        vec = func.to_tsvector(literal_column("'simple'::regconfig"), model.content)
        q = func.to_tsquery(literal_column("'simple'::regconfig"), bindparam("tq", tq))
        rows = (base.with_entities(model.id).filter(vec.op("@@")(q))
                .order_by(func.ts_rank(vec, q).desc(), model.id.desc()).limit(limit).all())
        return [r[0] for r in rows]
    terms = [t for t in {_stem(w) for w in _TOKEN.findall(query.lower())} if len(t) >= 3][:12]
    if not terms:
        return []
    rows = (base.with_entities(model.id).filter(or_(*[model.content.ilike(f"%{t}%") for t in terms]))
            .order_by(model.id.desc()).limit(limit).all())
    return [r[0] for r in rows]


def _pg_vector_candidates(base, model, qvec, emb_model: str, limit: int) -> List[int]:
    """Exact cosine over every stored embedding in the scopes — the fallback when Qdrant can't answer."""
    scored = []
    for rid, raw, m in base.with_entities(model.id, model.embedding, model.embedding_model).filter(
            model.embedding.isnot(None)).yield_per(1000):
        if m not in (None, emb_model):
            continue
        try:
            scored.append((cos(qvec, json.loads(raw)), rid))
        except ValueError:
            continue
    scored.sort(reverse=True)
    return [rid for _, rid in scored[:limit]]


def search(db, model, *, table: str, scopes: Sequence[str], query: str, k: int,
           kinds: Optional[Sequence[str]] = None, layers: Optional[Sequence[str]] = None,
           min_relevance: float = 0.0, user_id: Optional[int] = None) -> List[Tuple[Any, float, float]]:
    """``[(row, score, relevance)]`` best first; rows are ORM objects already filtered by scope/status/TTL."""
    from .embeddings import pipeline
    from .vector_store import store

    now = datetime.utcnow()
    want = max(k * 6, 30)
    base = _base(db, model, scopes, table, kinds, layers, now)
    emb = pipeline().embed_one(query[:500], retries=1, budget_s=5.0)
    qvec = emb.vectors[0] if emb else None
    ranked: Dict[str, List[int]] = {}
    if qvec is not None:
        hits = store().search(emb.model, emb.dim, qvec, scopes=scopes, user_id=user_id, table=table,
                              kinds=kinds if table == "agent" else None,
                              layers=layers if table == "layer" else None, limit=want)
        if hits is not None:
            stats["vector"] += 1
            ranked["vector"] = [rid for rid, _ in hits]
        else:
            stats["pg_vector"] += 1
            ranked["vector"] = _pg_vector_candidates(base, model, qvec, emb.model, want)
    ranked["lexical"] = _lexical_candidates(db, model, base, query, want)
    stats["lexical"] += 1
    ids = {i for lst in ranked.values() for i in lst}
    if not ids and qvec is None and not _is_pg(db):
        stats["scan"] += 1
        ids = {r[0] for r in base.with_entities(model.id).order_by(model.id.desc()).limit(2000)}
    if not ids:
        return []
    rows = base.filter(model.id.in_(list(ids))).all()
    rrf = {}
    for lst in ranked.values():
        for rank, rid in enumerate(lst):
            rrf[rid] = rrf.get(rid, 0.0) + 1.0 / (RRF_K + rank + 1)
    best_rrf = max(rrf.values(), default=0.0) or 1.0
    out = []
    for r in rows:
        rel = None
        if qvec is not None and r.embedding and getattr(r, "embedding_model", None) in (None, emb.model):
            try:
                rel = cos(qvec, json.loads(r.embedding))
            except ValueError:
                rel = None
        if rel is None:
            rel = lexical(query, r.content)
        if rel < min_relevance:
            continue
        age = max((now - (r.updated_at or r.created_at or now)).total_seconds() / 86400.0, 0.0)
        hits_n = getattr(r, "hits", 0) or 0
        score = (0.55 * rel + 0.15 * rrf.get(r.id, 0.0) / best_rrf + 0.10 * (r.importance or 1) / 5
                 + 0.10 * 0.5 ** (age / 30.0) + 0.05 * min(hits_n, 10) / 10
                 + 0.05 * P.TRUST_RANK.get(r.trust_level, 0) / 4)
        out.append((r, score, rel))
    out.sort(key=lambda x: x[1], reverse=True)
    return out[:k]


def describe() -> Dict[str, Any]:
    from .embeddings import pipeline
    from .vector_store import store

    return {"retrieval": dict(stats), "qdrant": {"configured": store().configured, "available": store().available,
                                                 **store().counters},
            "embeddings": dict(pipeline().counters)}
