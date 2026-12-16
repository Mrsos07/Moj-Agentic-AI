"""الذاكرة التحليلية والتخزين المؤقت على SQLite مع بحث دلالي بالمتجهات.

بنية مكافئة لـ PostgreSQL + pgvector تعمل بلا خادم: المتجهات تُخزَّن BLOB والتشابه يُحسب بـ numpy.
سياسة الاحتفاظ: لكل سجل تاريخ انتهاء؛ تحليلات الحسابات مدتها أقصر، ولا يُحفظ منها إلا الملخص الموضوعي.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import uuid
from datetime import timedelta

import numpy as np

from .config import get_settings
from .models import now_utc

_SCHEMA = """
CREATE TABLE IF NOT EXISTS analyses (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,            -- hashtag | account | post | image | video | narrative | coordination | claim | comparison | context | reply_draft
    subject TEXT NOT NULL,         -- الهاشتاق أو رابط المنشور أو نص الادعاء
    summary TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    embed_backend TEXT,
    embedding BLOB
);
CREATE INDEX IF NOT EXISTS idx_analyses_kind ON analyses(kind, created_at);
CREATE INDEX IF NOT EXISTS idx_analyses_subject ON analyses(subject);
CREATE TABLE IF NOT EXISTS monitors (
    hashtag TEXT PRIMARY KEY,
    config TEXT NOT NULL,
    baseline TEXT,
    created_at TEXT NOT NULL,
    last_run TEXT,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS alerts (
    id TEXT PRIMARY KEY,
    hashtag TEXT NOT NULL,
    kind TEXT NOT NULL,
    message TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cache (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
"""

_local = threading.local()
_init_lock = threading.Lock()
_initialized: set[str] = set()


def close_connection() -> None:
    conn = getattr(_local, "conn", None)
    if conn is not None:
        conn.close()
        _local.conn = None


def _conn() -> sqlite3.Connection:
    path = str(get_settings().db_path)
    conn = getattr(_local, "conn", None)
    if conn is None or getattr(_local, "path", None) != path:
        close_connection()
        conn = sqlite3.connect(path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        _local.conn, _local.path = conn, path
    if path not in _initialized:
        with _init_lock:
            conn.executescript(_SCHEMA)
            conn.commit()
            _initialized.add(path)
    return conn


def _iso_now() -> str:
    return now_utc().isoformat()


# ------------------------------------------------------------------ cache

def cache_key(*parts) -> str:
    raw = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def cache_get(key: str):
    row = _conn().execute("SELECT value, expires_at FROM cache WHERE key=?", (key,)).fetchone()
    if not row or row["expires_at"] < _iso_now():
        return None
    return json.loads(row["value"])


def cache_set(key: str, value, ttl_seconds: int | None = None) -> None:
    ttl = ttl_seconds if ttl_seconds is not None else get_settings().cache_ttl_seconds
    exp = (now_utc() + timedelta(seconds=ttl)).isoformat()
    c = _conn()
    c.execute("INSERT OR REPLACE INTO cache(key, value, expires_at) VALUES (?,?,?)",
              (key, json.dumps(value, ensure_ascii=False, default=str), exp))
    c.commit()


# ------------------------------------------------------------------ analyses

async def save_analysis(kind: str, subject: str, summary: str, payload: dict,
                        retention_days: int | None = None) -> str:
    from .ai.embeddings import embed_stable  # استيراد متأخر لتجنب الدوران
    s = get_settings()
    days = retention_days if retention_days is not None else (
        s.account_retention_days if kind == "account" else s.retention_days)
    vec, backend = await embed_stable([f"{subject}\n{summary}"])
    aid = uuid.uuid4().hex[:16]
    c = _conn()
    c.execute(
        "INSERT INTO analyses(id, kind, subject, summary, payload, created_at, expires_at, embed_backend, embedding)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (aid, kind, subject, summary, json.dumps(payload, ensure_ascii=False, default=str), _iso_now(),
         (now_utc() + timedelta(days=days)).isoformat(), backend, vec[0].astype(np.float32).tobytes()))
    c.commit()
    return aid


def get_analysis(analysis_id: str) -> dict | None:
    row = _conn().execute("SELECT * FROM analyses WHERE id=? AND expires_at>=?",
                          (analysis_id, _iso_now())).fetchone()
    return _row(row, with_payload=True) if row else None


def _row(row: sqlite3.Row, with_payload: bool = False) -> dict:
    d = {"id": row["id"], "kind": row["kind"], "subject": row["subject"], "summary": row["summary"],
         "created_at": row["created_at"], "expires_at": row["expires_at"]}
    if with_payload:
        d["payload"] = json.loads(row["payload"])
    return d


def latest_analysis(kind: str, subject: str) -> dict | None:
    row = _conn().execute(
        "SELECT * FROM analyses WHERE kind=? AND subject=? AND expires_at>=? ORDER BY created_at DESC LIMIT 1",
        (kind, subject, _iso_now())).fetchone()
    return _row(row, with_payload=True) if row else None


def recent_by_kind(kind: str, limit: int = 20) -> list[dict]:
    rows = _conn().execute(
        "SELECT * FROM analyses WHERE kind=? AND expires_at>=? ORDER BY created_at DESC LIMIT ?",
        (kind, _iso_now(), limit)).fetchall()
    return [_row(r, with_payload=True) for r in rows]


async def search(query: str, kind: str | None = None, limit: int = 10,
                 since: str | None = None) -> tuple[list[dict], str]:
    """بحث دلالي في الذاكرة. يعيد (النتائج، نوع البحث المستخدم)."""
    from .ai.embeddings import embed_stable
    sql = "SELECT * FROM analyses WHERE expires_at>=?"
    params: list = [_iso_now()]
    if kind:
        sql += " AND kind=?"
        params.append(kind)
    if since:
        sql += " AND created_at>=?"
        params.append(since)
    rows = _conn().execute(sql, params).fetchall()
    if not rows:
        return [], "none"
    if not query.strip():
        rows = sorted(rows, key=lambda r: r["created_at"], reverse=True)[:limit]
        return [_row(r) for r in rows], "recent"
    qvec, backend = await embed_stable([query])
    q = qvec[0]
    scored = []
    for r in rows:
        if r["embedding"] is None or r["embed_backend"] != backend:
            continue
        v = np.frombuffer(r["embedding"], dtype=np.float32)
        if v.shape != q.shape:
            continue
        scored.append((float(np.dot(q, v)), r))
    mode = backend            # semantic:<model> أو local-lexical
    if not scored:  # لا متجهات متوافقة: بحث نصي
        ql = query.lower()
        scored = [(1.0, r) for r in rows if ql in (r["subject"] + " " + r["summary"]).lower()]
        mode = "keyword"
    scored.sort(key=lambda x: x[0], reverse=True)
    out = []
    for score, r in scored[:limit]:
        d = _row(r)
        d["score"] = round(score, 4)
        out.append(d)
    return out, mode


def delete_analysis(analysis_id: str) -> bool:
    c = _conn()
    cur = c.execute("DELETE FROM analyses WHERE id=?", (analysis_id,))
    c.commit()
    return cur.rowcount > 0


def forget_subject(subject: str) -> int:
    c = _conn()
    cur = c.execute("DELETE FROM analyses WHERE subject=?", (subject,))
    c.commit()
    return cur.rowcount


def purge_expired() -> dict:
    c = _conn()
    now = _iso_now()
    a = c.execute("DELETE FROM analyses WHERE expires_at<?", (now,)).rowcount
    k = c.execute("DELETE FROM cache WHERE expires_at<?", (now,)).rowcount
    old = (now_utc() - timedelta(days=get_settings().retention_days)).isoformat()
    al = c.execute("DELETE FROM alerts WHERE created_at<?", (old,)).rowcount
    c.commit()
    return {"analyses_deleted": a, "cache_deleted": k, "alerts_deleted": al}


def stats() -> dict:
    c = _conn()
    kinds = {r["kind"]: r["n"] for r in c.execute(
        "SELECT kind, COUNT(*) n FROM analyses WHERE expires_at>=? GROUP BY kind", (_iso_now(),))}
    s = get_settings()
    return {
        "analyses_by_kind": kinds,
        "total": sum(kinds.values()),
        "monitors": c.execute("SELECT COUNT(*) FROM monitors WHERE active=1").fetchone()[0],
        "alerts": c.execute("SELECT COUNT(*) FROM alerts").fetchone()[0],
        "retention_policy": {
            "default_days": s.retention_days,
            "account_days": s.account_retention_days,
            "note": "تحليلات الحسابات تُحفظ ملخصاً موضوعياً فقط ولمدة أقصر، وتُحذف السجلات تلقائياً بعد انتهاء مدتها",
        },
    }


# ------------------------------------------------------------------ monitors / alerts

def monitor_upsert(hashtag: str, config: dict, baseline: dict | None = None) -> None:
    c = _conn()
    row = c.execute("SELECT hashtag FROM monitors WHERE hashtag=?", (hashtag,)).fetchone()
    if row:
        c.execute("UPDATE monitors SET config=?, active=1 WHERE hashtag=?",
                  (json.dumps(config, ensure_ascii=False), hashtag))
        if baseline is not None:
            c.execute("UPDATE monitors SET baseline=?, last_run=? WHERE hashtag=?",
                      (json.dumps(baseline, ensure_ascii=False, default=str), _iso_now(), hashtag))
    else:
        c.execute("INSERT INTO monitors(hashtag, config, baseline, created_at, last_run) VALUES (?,?,?,?,?)",
                  (hashtag, json.dumps(config, ensure_ascii=False),
                   json.dumps(baseline, ensure_ascii=False, default=str) if baseline is not None else None,
                   _iso_now(), _iso_now() if baseline is not None else None))
    c.commit()


def monitor_get(hashtag: str) -> dict | None:
    row = _conn().execute("SELECT * FROM monitors WHERE hashtag=?", (hashtag,)).fetchone()
    if not row:
        return None
    return {"hashtag": row["hashtag"], "config": json.loads(row["config"]),
            "baseline": json.loads(row["baseline"]) if row["baseline"] else None,
            "created_at": row["created_at"], "last_run": row["last_run"], "active": bool(row["active"])}


def monitor_list(active_only: bool = True) -> list[dict]:
    sql = "SELECT hashtag FROM monitors" + (" WHERE active=1" if active_only else "")
    return [monitor_get(r["hashtag"]) for r in _conn().execute(sql).fetchall()]


def monitor_stop(hashtag: str) -> bool:
    c = _conn()
    cur = c.execute("UPDATE monitors SET active=0 WHERE hashtag=?", (hashtag,))
    c.commit()
    return cur.rowcount > 0


def alert_add(hashtag: str, kind: str, message: str, payload: dict) -> str:
    aid = uuid.uuid4().hex[:12]
    c = _conn()
    c.execute("INSERT INTO alerts(id, hashtag, kind, message, payload, created_at) VALUES (?,?,?,?,?,?)",
              (aid, hashtag, kind, message, json.dumps(payload, ensure_ascii=False, default=str), _iso_now()))
    c.commit()
    return aid


def alert_list(hashtag: str | None = None, limit: int = 50) -> list[dict]:
    sql, params = "SELECT * FROM alerts", []
    if hashtag:
        sql += " WHERE hashtag=?"
        params.append(hashtag)
    sql += " ORDER BY created_at DESC LIMIT ?"
    params.append(limit)
    return [{"id": r["id"], "hashtag": r["hashtag"], "kind": r["kind"], "message": r["message"],
             "payload": json.loads(r["payload"]), "created_at": r["created_at"]}
            for r in _conn().execute(sql, params).fetchall()]
