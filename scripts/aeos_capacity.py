"""AEOS concurrency capacity: N cycles running AT THE SAME TIME on the real durable runtime (disposable PostgreSQL).

    MOJ_TEST_DATABASE_URL=… python scripts/aeos_capacity.py --levels 10,25,50,100,200 [--scale 1.0] [--out f.json]
    … --soak-minutes 20 --soak-level 50          (soak: continuous waves, RSS/threads/connections sampled)

The cycle is synthetic but representative, built from measured baselines (docs/acceptance/ACCEPTANCE_CRITERIA.md):
- real durable queue: claim (CAS), lease, heartbeat, start, finish — exactly as production workers;
- real PostgreSQL work per phase (shared_state write per phase, realtime outbox notification at the end);
- ``--llm-calls`` LLM calls through the real LLM gateway (ledger, breaker, budget) with a fake provider whose latency
  is lognormal fitted to the live p50 1.39 s / p95 3.28 s and live token sizes (2 900 in / 177 out), inside the
  ``llm`` bulkhead;
- one browser read with probability ``--browser-share`` inside the ``browser`` bulkhead (``--browser-slots``,
  lognormal median 4 s), and an MCP call inside the ``mcp`` bulkhead.
``--scale`` multiplies every simulated latency (1.0 = real timings). It does NOT hit X, OpenRouter or a browser.
Reports per level: wall, throughput, cycle p50/p95/p99, queue lag p50/p95, error rate, lost/duplicated jobs,
overhead vs ideal, CPU/RSS/threads, PostgreSQL connections, bulkhead waits/rejections, token cost.
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import os
import random
import statistics
import sys
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.pop("DATABASE_URL", None)
sys.stdout.reconfigure(encoding="utf-8")

import psutil  # noqa: E402

from app.db.testing import use_temp_database  # noqa: E402
from app.db import database as DB  # noqa: E402

LLM_MU, LLM_SIGMA = math.log(1.39), math.log(3.28 / 1.39) / 1.645


def pct(values, q):
    v = sorted(values)
    return round(v[min(len(v) - 1, int(q * len(v)))], 3) if v else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--levels", default="10,25,50,100,200")
    ap.add_argument("--scale", type=float, default=1.0)
    ap.add_argument("--phases", type=int, default=8)
    ap.add_argument("--llm-calls", type=int, default=6)
    ap.add_argument("--browser-share", type=float, default=0.5)
    ap.add_argument("--browser-slots", type=int, default=10)
    ap.add_argument("--llm-slots", type=int, default=4, help="AEOS_LLM_MAX_CONCURRENCY per worker process (prod default 4)")
    ap.add_argument("--soak-minutes", type=float, default=0)
    ap.add_argument("--soak-level", type=int, default=50)
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)

    os.environ.update(BULKHEAD_BROWSER=str(a.browser_slots), BULKHEAD_LLM=str(a.llm_slots), BULKHEAD_MCP="16",
                      BULKHEAD_BROWSER_WAIT_SECONDS="900", BULKHEAD_LLM_WAIT_SECONDS="900")
    use_temp_database()
    from app.aeos.core.events import Event, EventType
    from app.aeos.runtime.budget import llm_slot
    from app.aeos.runtime.config import WorkerConfig
    from app.aeos.runtime.durable_queue import DbJobQueue
    from app.aeos.runtime.durable_workers import DurableWorkerPool
    from app.core import bulkheads, llm_gateway as GW
    from app.core.llm_provider import LLMEndpoint
    from app.db import models as M
    from app.services import shared_state as SS, task_checkpoints as TC

    class FakeLLM:
        def __init__(self):
            self.chat = self
            self.completions = self

        def create(self, **kw):
            time.sleep(random.lognormvariate(LLM_MU, LLM_SIGMA) * a.scale)
            usage = SimpleNamespace(prompt_tokens=int(random.gauss(2900, 400)), completion_tokens=int(random.gauss(177, 40)),
                                    cost=None)
            return SimpleNamespace(usage=usage, choices=[SimpleNamespace(message=SimpleNamespace(content="ok", tool_calls=None))])

    GW._client_for = lambda endpoint, cache=None: FakeLLM()
    endpoint = LLMEndpoint(provider="openrouter", api_key="bench", base_url="https://bench.invalid/v1",
                           model="openai/gpt-5.4-mini", embedding_model="e", image_model="i", max_tokens=800, temperature=0.7)
    runs = collections.Counter()
    durations, errors = [], []
    lock = threading.Lock()

    class Runtime:
        def run_cycle(self, employee_id, event, *, lease=None, budget=None, queue=None):
            t0 = time.monotonic()
            queue.start(lease)
            with lock:
                runs[lease.job_id] += 1
            try:
                for ph in range(a.phases):
                    SS.put("bench_phase", f"{lease.job_id}:{ph}", {"phase": ph, "at": time.time()}, ttl=3600)
                    if ph < a.llm_calls:
                        with llm_slot():
                            GW.chat(endpoint, [{"role": "user", "content": "x" * 400}], task="bench")
                    if ph == 2 and random.random() < a.browser_share:
                        with bulkheads.get("browser")():
                            time.sleep(random.lognormvariate(math.log(4.0), 0.4) * a.scale)
                    if ph == 3:
                        with bulkheads.get("mcp")():
                            time.sleep(0.3 * a.scale)
                TC.outbox_record(lease.tenant_id or 1, {"type": "assistant_message", "message": f"cycle {lease.job_id} done"})
            except Exception as exc:  # noqa: BLE001
                with lock:
                    errors.append(f"{type(exc).__name__}: {str(exc)[:120]}")
                raise
            finally:
                with lock:
                    durations.append(time.monotonic() - t0)
            return {"cycle_id": uuid.uuid4().hex, "results": []}

    with DB.SessionLocal() as s:
        users = [M.User(email=f"cap{i}-{uuid.uuid4().hex[:6]}@example.com", password_hash="h") for i in range(10)]
        s.add_all(users)
        s.flush()
        emps = [M.AIEmployee(id=uuid.uuid4().hex, user_id=users[i % 10].id, platform="x", account_username=f"c{i}")
                for i in range(max([int(x) for x in a.levels.split(",") if x] or [0]) + a.soak_level)]
        s.add_all(emps)
        s.commit()
        pairs = [(e.id, e.user_id) for e in emps]

    proc = psutil.Process()

    def pg_connections():
        from sqlalchemy import text

        with DB.engine.connect() as c:
            return c.execute(text("select count(*) from pg_stat_activity where datname = current_database()")).scalar()

    def run_level(n, jobs, tag):
        runs.clear()
        durations.clear()
        errors.clear()
        cfg = WorkerConfig.from_env({"AEOS_WORKERS": str(n), "AEOS_TENANT_MAX_ACTIVE": str(n), "AEOS_POLL_SECONDS": "0.05",
                                     "AEOS_QUEUE_MAX_DEPTH": str(jobs * 2 + 10), "AEOS_WORKER_ID": f"cap-{tag}",
                                     "AEOS_LEASE_SECONDS": "120",
                                     "AEOS_LLM_MAX_CONCURRENCY": str(a.llm_slots)})
        q = DbJobQueue(cfg)
        ids = [q.submit(pairs[i % len(pairs)][0], Event(EventType.MANUAL, employee_id=pairs[i % len(pairs)][0]),
                        tenant_id=pairs[i % len(pairs)][1])[0] for i in range(jobs)]
        pool = DurableWorkerPool(q, Runtime(), cfg)
        samples = {"cpu": [], "rss_mb": [], "threads": [], "pg_conn": []}
        stop = threading.Event()

        def sampler():
            proc.cpu_percent(None)
            while not stop.wait(1.0):
                samples["cpu"].append(proc.cpu_percent(None))
                samples["rss_mb"].append(proc.memory_info().rss / 2 ** 20)
                samples["threads"].append(proc.num_threads())
                try:
                    samples["pg_conn"].append(pg_connections())
                except Exception:  # noqa: BLE001
                    pass

        th = threading.Thread(target=sampler, daemon=True)
        th.start()
        t0 = time.monotonic()
        pool.start()
        terminal = ("COMPLETED", "FAILED", "TIMED_OUT", "CANCELLED")
        while time.monotonic() - t0 < 1800:
            with DB.SessionLocal() as s:     # only THIS level's jobs (earlier levels share the database)
                finished = s.query(M.ExecutionJobRecord).filter(M.ExecutionJobRecord.job_id.in_(ids),
                                                                M.ExecutionJobRecord.status.in_(terminal)).count()
            if finished >= jobs:
                break
            time.sleep(0.5)
        wall = time.monotonic() - t0
        pool.stop(drain=True, timeout=10)
        stop.set()
        th.join(3)
        with DB.SessionLocal() as s:
            rows = s.query(M.ExecutionJobRecord).filter(M.ExecutionJobRecord.job_id.in_(ids)).all()
            lags = [(r.started_at - r.created_at).total_seconds() for r in rows if r.started_at]
            done = sum(1 for r in rows if r.status == "COMPLETED")
            not_done = sum(1 for r in rows if r.status != "COMPLETED")
            found = len(rows)
            usage = s.execute(__import__("sqlalchemy").text(
                "select count(*), coalesce(sum(prompt_tokens+completion_tokens),0), coalesce(sum(estimated_cost_usd),0) "
                "from llm_usage where task='bench'")).fetchone()
            s.execute(__import__("sqlalchemy").text("delete from llm_usage where task='bench'"))
            s.commit()
        mean_cycle = statistics.mean(durations) if durations else 0
        waves = math.ceil(jobs / n)
        ideal = mean_cycle * waves
        bh = bulkheads.stats()
        res = {"level": n, "jobs": jobs, "completed": done, "lost": jobs - found + not_done,
               "duplicated_runs": sum(c - 1 for c in runs.values() if c > 1),
               "error_rate": round(1 - done / jobs, 4), "errors": errors[:5],
               "wall_s": round(wall, 1), "cycles_per_min": round(done / wall * 60, 1),
               "cycle_s": {"p50": pct(durations, .5), "p95": pct(durations, .95), "p99": pct(durations, .99)},
               "queue_lag_s": {"p50": pct(lags, .5), "p95": pct(lags, .95)},
               "overhead_pct_vs_ideal": round((wall - ideal) / wall * 100, 1) if wall and ideal else None,
               "cpu_pct": {"avg": round(statistics.mean(samples["cpu"]), 1) if samples["cpu"] else None, "max": max(samples["cpu"] or [0])},
               "rss_mb": {"start": round(samples["rss_mb"][0], 1) if samples["rss_mb"] else None,
                          "max": round(max(samples["rss_mb"] or [0]), 1), "end": round(samples["rss_mb"][-1], 1) if samples["rss_mb"] else None},
               "threads_max": max(samples["threads"] or [0]), "pg_connections_max": max(samples["pg_conn"] or [0]),
               "llm": {"calls": usage[0], "tokens": int(usage[1]), "estimated_usd": round(float(usage[2]), 4)},
               "bulkheads": {k: {"rejected": v["rejected"], "waited": v["waited"]} for k, v in bh.items()}}
        print(json.dumps(res, ensure_ascii=False), flush=True)
        GW.reset_for_tests()
        return res

    results = {"params": vars(a), "levels": []}
    for n in (int(x) for x in a.levels.split(",") if x):
        results["levels"].append(run_level(n, n, f"l{n}"))
    if a.soak_minutes:
        soak = []
        end = time.time() + a.soak_minutes * 60
        i = 0
        while time.time() < end:
            soak.append(run_level(a.soak_level, a.soak_level, f"soak{i}"))
            i += 1
        rss = [w["rss_mb"]["end"] for w in soak if w["rss_mb"]["end"]]
        warm = rss[1:] or rss
        results["soak"] = {"waves": len(soak), "minutes": a.soak_minutes,
                           "rss_after_warmup_mb": warm[:1] + warm[-1:],
                           "rss_growth_pct": round((warm[-1] - warm[0]) / warm[0] * 100, 1) if len(warm) > 1 else 0.0,
                           "threads_max": [w["threads_max"] for w in soak], "pg_connections_max": [w["pg_connections_max"] for w in soak],
                           "errors": sum(len(w["errors"]) for w in soak), "lost": sum(w["lost"] for w in soak),
                           "duplicated_runs": sum(w["duplicated_runs"] for w in soak)}
        print("SOAK", json.dumps(results["soak"], ensure_ascii=False), flush=True)
    if a.out:
        Path(a.out).write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
