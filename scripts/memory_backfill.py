"""Build, verify and repair the Qdrant memory index from PostgreSQL (the source of truth).

    python scripts/memory_backfill.py              # resumable backfill: enqueue after the saved cursor, then index
    python scripts/memory_backfill.py --status     # health, collections, outbox and cursors
    python scripts/memory_backfill.py --verify     # compare PostgreSQL with Qdrant without changing anything
    python scripts/memory_backfill.py --reconcile  # enqueue missing points, delete stale ones, mark READY
    python scripts/memory_backfill.py --retry-dead # move DLQ entries back to PENDING
    python scripts/memory_backfill.py --drop-stale # drop collections of older embedding models (after READY)

Changing the embedding model creates a new collection; run the backfill again and the old one keeps serving
nothing (search uses the current model's collection plus PostgreSQL full-text) until it's dropped.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("PYTHONUTF8", "1")
sys.stdout.reconfigure(encoding="utf-8")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--reconcile", action="store_true")
    ap.add_argument("--retry-dead", action="store_true")
    ap.add_argument("--drop-stale", action="store_true")
    ap.add_argument("--batch", type=int, default=500)
    ap.add_argument("--limit", type=int, default=None, help="enqueue at most N rows this run (resume later)")
    args = ap.parse_args(argv)

    from app.db import database
    from app.db.models import MemoryIndexState
    from app.aeos.memory import indexer
    from app.aeos.memory.vector_store import store

    st = store()
    health = st.health()
    if args.status:
        with database.SessionLocal() as db:
            states = [{c: getattr(s, c) for c in ("name", "model", "dim", "status", "cursor_agent", "cursor_layer",
                                                  "enqueued", "finished_at", "verified_at")}
                      for s in db.query(MemoryIndexState)]
        print(json.dumps({"health": health, "outbox": indexer.outbox_counts(), "states": states},
                         ensure_ascii=False, indent=2, default=str))
        return 0
    if not health.get("ok"):
        print(f"Qdrant unavailable: {health.get('reason')}")
        return 2
    if args.retry_dead:
        print(f"moved {indexer.retry_dead()} DLQ entries back to PENDING")
        return 0
    if args.verify or args.reconcile:
        res = indexer.reconcile(fix=args.reconcile)
        if args.reconcile:
            indexer.MemoryIndexer().drain()
            res = indexer.reconcile(fix=False)
        print(json.dumps(res, ensure_ascii=False, indent=2, default=str))
        return 0 if res.get("ok") and not res.get("missing") and not res.get("stale") else 1
    if args.drop_stale:
        cur = indexer.current_collection()
        if cur is None:
            print("no embedding provider configured")
            return 2
        for name in st.list_collections():
            if name != cur[0]:
                st.drop(name)
                print(f"dropped {name}")
        return 0

    res = indexer.backfill(batch=args.batch, limit=args.limit,
                           progress=lambda t, last, total: print(f"  enqueued {table_label(t)} up to id {last} (total {total})"))
    print(json.dumps(res, ensure_ascii=False, indent=2, default=str))
    worker = indexer.MemoryIndexer()
    print(f"indexed {worker.drain()} outbox entries")
    res = indexer.reconcile(fix=False)
    print(json.dumps(res, ensure_ascii=False, indent=2, default=str))
    return 0 if res.get("ok") and not res.get("missing") and not res.get("stale") else 1


def table_label(t: str) -> str:
    return {"agent": "agent_memories", "layer": "employee_memories"}.get(t, t)


if __name__ == "__main__":
    raise SystemExit(main())
