# Capacity, resources and cost (measured 2026-12-06, main)

Node: 24 CPU, 31.4 GB RAM, Windows + Docker Desktop, PostgreSQL 18.7 (disposable DB). Tool: `scripts/aeos_capacity.py`
(real durable queue, leases, PG writes, LLM gateway + ledger; LLM latency sampled from the live p50 1.39 s / p95
3.28 s, 2 900/177 tokens per call; 6 LLM calls + 8 phases per cycle; 50 % of cycles do a 4 s browser read; one MCP
call). Raw results: `backups/acceptance/capacity*.json`, `soak.json`, `browser-load.json` (local, not in git).

## 1. Concurrent AEOS cycles — production default (`AEOS_LLM_MAX_CONCURRENCY=4` per worker)
| Concurrent | Completed | Cycle p50 / p95 | Throughput |
|---|---|---|---|
| 10 | 10/10 | 20.3 s / 23.3 s | 25.5 cycles/min |
| 25 | 25/25 | 50.4 s / 61.2 s | 28.6 cycles/min |
The 4 LLM slots are the ceiling: cycle time grows linearly with concurrency, throughput stays ≈ 25–28/min per worker
process (4 slots × 60/1.6 s ÷ 6 calls). (The 50 level of this run was cut short by a measurement-script bug, fixed.)

## 2. Concurrent AEOS cycles — tuned (`AEOS_LLM_MAX_CONCURRENCY=64`, `BULKHEAD_BROWSER=10`), ONE worker process
| Concurrent | Done | Lost | Dup | Errors | Wall | Cycles/min | Cycle p50/p95/p99 (ideal ≈ 11 s) | Queue lag p95 | Overhead vs ideal | CPU avg/max | RSS max | Threads | PG conns | Tokens | Est. cost |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 10 | 10 | 0 | 0 | 0 % | 15.0 s | 40 | 13.5/14.5/14.5 s | 0.27 s | 17.7 % | 7 / 41 % | 84 MB | 30 | 10 | 185 k | $0.21 |
| 25 | 25 | 0 | 0 | 0 % | 22.2 s | 67 | 10.9/18.0/21.7 s | 0.53 s | 48.2 % | 21 / 49 % | 87 MB | 60 | 13 | 466 k | $0.52 |
| 50 | 50 | 0 | 0 | 0 % | 22.1 s | 136 | 11.3/20.2/21.6 s | 1.04 s | 45.2 % | 65 / 232 % | 91 MB | 110 | 19 | 922 k | $1.03 |
| 100 | 100 | 0 | 0 | 0 % | 39.3 s | 153 | 15.8/32.9/38.1 s | 2.05 s | 52.6 % | 228 / 425 % | 96 MB | 207 | 30 | 1.86 M | $2.07 |
| **200** | **200** | **0** | **0** | **0 %** | **55.4 s** | **217** | **25.4/45.7/51.5 s** | **4.14 s** | 50.3 % | 113 / 365 % | 106 MB | 407 | **30 (pool max)** | 3.68 M | $4.10 |

Bottlenecks at 100–200 in one process: the DB pool (30) is fully used, the browser bulkhead (10 slots, 124 waits at
200), the LLM slots (618 waits at 200) and the GIL (407 threads). Correctness held at every level (0 lost, 0
duplicated, 0 errors). Latency overhead exceeds the 25 % criterion from 25 concurrent cycles in a single process.

## 3. Soak — 20 min, waves of 50 concurrent cycles (tuned)
47 waves = 2 350 cycles; 0 errors, 0 lost, 0 duplicated; process RSS 89.8 → 93.5 MB after warm-up (+4.1 %, criterion
≤ 10 %); threads flat (104–110); PostgreSQL connections bounded by the pool (18–30). No leak or accumulation.

## 4. Playwright per node (Patchright + Chrome, local 200 KB page, 5 navigations per task)
| Sessions | Reuse wave | Nav p50/p95 | Errors | Peak RSS | Per session |
|---|---|---|---|---|---|
| 10 | 1.45 s | 0.11/0.28 s | 0 | 6.4 GB | 640 MB |
| 20 | 3.88 s | 0.36/0.88 s | 0 | 13.6 GB | 678 MB |
| 40 | 15.2 s | 2.19/3.45 s | 0 | 25.0 GB | 624 MB |
At 40 sessions the node was near its free RAM (9.3 GB free at start), and navigation p95 rose 4× vs 20 — memory, not CPU, is the limit.

## 5. Recommended sizing for 200 concurrent cycles
- **Workers**: 4 worker containers × ~50 concurrent cycles each (`AEOS_WORKERS=50`, `AEOS_LLM_MAX_CONCURRENCY=16–32`,
  `DB_POOL_SIZE=20`, `DB_MAX_OVERFLOW=20`), 2 vCPU / 2–3 GB each. PostgreSQL `max_connections` ≥ 250 (4 × 40 + api +
  scheduler + browser + margin).
- **LLM provider**: 200 cycles × 6 calls ≈ 1 200 calls per wave → confirm the OpenRouter account's rate limits; set
  `LLM_RPM`/`LLM_BUDGET_*`. Estimated cost at the measured token sizes ≈ $0.02 per synthetic cycle (estimated price
  table; actual cost comes from `usage.cost`). Real cycles make more calls: measure on staging with a real tenant.
- **Browser**: X actions are the scarce resource — ≈ 650 MB per session; 10 sessions per 8 GB browser container;
  CloakBrowser free licence = 1 session (Pro needed for parallel).
- **MCP**: `BULKHEAD_MCP=16` per process showed no waits in this mix.
