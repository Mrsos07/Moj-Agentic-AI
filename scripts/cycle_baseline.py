"""خط أساس دورات AEOS من السجلات الفعلية — قراءة فقط (جلسة READ ONLY على PostgreSQL).

يجمع من ``execution_logs.outcome`` (تقرير الدورة الكامل) و``llm_usage`` و``execution_jobs``:
زمن الدورة P50/P95 لكل نوع حدث، انتظار الطابور، زمن كل مرحلة، أسباب التخطي والأخطاء،
نداءات LLM ورموزها وتكلفتها لكل دورة، واستدعاءات أدوات MCP والبحث. لا نصوص ولا معرّفات
في المخرج: أعداد وأسماء مراحل/أدوات فقط.

    python scripts/cycle_baseline.py [--limit 500] [--days 14] [--out docs/acceptance/aeos_efficiency/baseline.json]
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def pct(values, q):
    if not values:
        return None
    vals = sorted(values)
    k = max(0, min(len(vals) - 1, int(round(q / 100 * (len(vals) - 1)))))
    return vals[k]


def summary(values):
    values = [v for v in values if v is not None]
    if not values:
        return {"n": 0}
    return {"n": len(values), "p50": pct(values, 50), "p95": pct(values, 95),
            "mean": round(statistics.fmean(values), 1),
            "stdev": round(statistics.pstdev(values), 1) if len(values) > 1 else 0.0}


def _engine(sqlite_path: str = ""):
    if sqlite_path:   # نسخة SQLite تاريخية تُفتح للقراءة فقط (mode=ro) فلا تُعدَّل أبداً
        from sqlalchemy import create_engine

        uri = Path(sqlite_path).resolve().as_uri()
        return create_engine(f"sqlite:///file:{uri[len('file:///'):]}?mode=ro&uri=true")
    from app.db.database import engine

    return engine


def collect(limit: int, days: int, sqlite_path: str = ""):
    from sqlalchemy import text

    from app.db.database import is_postgres

    engine = _engine(sqlite_path)
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)
    with engine.connect() as conn:
        if is_postgres(engine):
            conn.execute(text("SET TRANSACTION READ ONLY"))
        rows = conn.execute(text(
            "SELECT cycle_id, event_type, duration_ms, outcome, success FROM execution_logs "
            "WHERE created_at >= :since AND phase = 'cycle' ORDER BY created_at DESC LIMIT :lim"),
            {"since": since, "lim": limit}).fetchall()
        if not rows:   # سجلات أقدم بلا phase='cycle'
            rows = conn.execute(text(
                "SELECT cycle_id, event_type, duration_ms, outcome, success FROM execution_logs "
                "WHERE created_at >= :since ORDER BY created_at DESC LIMIT :lim"),
                {"since": since, "lim": limit}).fetchall()
        cycle_ids = [r[0] for r in rows if r[0]]
        usage = defaultdict(lambda: {"calls": 0, "prompt": 0, "completion": 0, "cost": 0.0, "cached": 0,
                                     "tasks": Counter()})
        try:
            for cid, task, p, c, cost, cached in conn.execute(text(
                    "SELECT cycle_id, task, prompt_tokens, completion_tokens, "
                    "COALESCE(actual_cost_usd, estimated_cost_usd), cached FROM llm_usage "
                    "WHERE created_at >= :since AND cycle_id IS NOT NULL"), {"since": since}):
                u = usage[cid]
                u["calls"] += 1
                u["prompt"] += int(p or 0)
                u["completion"] += int(c or 0)
                u["cost"] += float(cost or 0)
                u["cached"] += int(bool(cached))
                u["tasks"][task] += 1
        except Exception as exc:  # noqa: BLE001 - جدول غير موجود في تثبيت قديم
            print(f"llm_usage unavailable: {type(exc).__name__}", file=sys.stderr)
        waits = []
        try:
            for created, started in conn.execute(text(
                    "SELECT created_at, started_at FROM execution_jobs WHERE created_at >= :since "
                    "AND started_at IS NOT NULL"), {"since": since}):
                waits.append(int((started - created).total_seconds() * 1000))
        except Exception as exc:  # noqa: BLE001
            print(f"execution_jobs unavailable: {type(exc).__name__}", file=sys.stderr)
    return rows, usage, waits, cycle_ids


def analyze(rows, usage, waits):
    by_event = defaultdict(list)
    phase_ms = defaultdict(list)
    skips, errors, tools, research_sources = Counter(), Counter(), Counter(), Counter()
    actions, statuses = Counter(), Counter()
    per_cycle_llm = defaultdict(list)
    research_per_cycle, tool_calls_per_cycle = [], []
    for cid, etype, dur, outcome, _ok in rows:
        try:
            rep = json.loads(outcome or "{}")
        except ValueError:
            rep = {}
        if not isinstance(rep, dict):
            rep = {}
        dur = dur or rep.get("duration_ms")
        by_event[etype or rep.get("event_type") or "?"].append(dur)
        for name, ms in (rep.get("phase_timings_ms") or {}).items():
            phase_ms[name].append(ms)
        for name in (rep.get("phase_skips") or {}):
            skips[name] += 1
        for name in rep.get("phase_errors") or []:
            errors[name] += 1
        calls = rep.get("tool_calls") or []
        tool_calls_per_cycle.append(sum(len(c.get("tools") or []) for c in calls if isinstance(c, dict)))
        for c in calls:
            for t in (c.get("tools") or []) if isinstance(c, dict) else []:
                tools[str(t).split(".")[-1] if "." in str(t) else str(t)] += 1
        res = rep.get("research") or []
        research_per_cycle.append(len(res))
        for r in res:
            for s in (r.get("sources") or []) if isinstance(r, dict) else []:
                research_sources[str(s)] += 1
        for r in rep.get("results") or []:
            if isinstance(r, dict):
                actions[r.get("capability") or "?"] += 1
                statuses[r.get("status") or ("succeeded" if r.get("success") else "failed")] += 1
        u = usage.get(cid)
        if u:
            per_cycle_llm["calls"].append(u["calls"])
            per_cycle_llm["prompt_tokens"].append(u["prompt"])
            per_cycle_llm["completion_tokens"].append(u["completion"])
            per_cycle_llm["cost_usd_x1e6"].append(int(u["cost"] * 1e6))
    llm_tasks = Counter()
    for u in usage.values():
        llm_tasks.update(u["tasks"])
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "cycles": len(rows),
        "cycle_ms_by_event": {k: summary(v) for k, v in by_event.items()},
        "cycle_ms_all": summary([d for v in by_event.values() for d in v]),
        "queue_wait_ms": summary(waits),
        "phase_ms": {k: summary(v) for k, v in sorted(phase_ms.items())},
        "phase_skips": dict(skips.most_common()),
        "phase_errors": dict(errors.most_common()),
        "llm_per_cycle": {k: summary(v) for k, v in per_cycle_llm.items()},
        "llm_cycles_with_usage": len(per_cycle_llm.get("calls", [])),
        "llm_tasks": dict(llm_tasks.most_common()),
        "mcp_tool_calls_per_cycle": summary(tool_calls_per_cycle),
        "mcp_tools": dict(tools.most_common()),
        "research_per_cycle": summary(research_per_cycle),
        "research_sources": dict(research_sources.most_common()),
        "actions": dict(actions.most_common()),
        "action_status": dict(statuses.most_common()),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=500)
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--sqlite", default="", help="نسخة SQLite تاريخية (قراءة فقط) بدل DATABASE_URL")
    ap.add_argument("--out", default=str(ROOT / "docs" / "acceptance" / "aeos_efficiency" / "baseline.json"))
    a = ap.parse_args()
    rows, usage, waits, _ = collect(a.limit, a.days, a.sqlite)
    report = analyze(rows, usage, waits)
    report["source"] = "sqlite-backup (read-only)" if a.sqlite else "DATABASE_URL (read-only)"
    report["window_days"] = a.days
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("cycles", "cycle_ms_all", "queue_wait_ms", "llm_per_cycle")},
                     ensure_ascii=False))
    print(f"written {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
