# Acceptance criteria — fixed BEFORE the final test campaign (2026-12-06)

Written before any run of the campaign. No SLA has been approved by the owner, so latency thresholds are derived from
measured baselines, not assumed. A criterion that cannot be measured on this machine is marked N/A with the reason.

## Baselines (measured on the live system / earlier measured runs)
| Baseline | Value | Source |
|---|---|---|
| LLM call latency (live, `llm_usage`, 71 ok calls) | p50 1.39 s · p95 3.28 s | OpenRouter `openai/gpt-5.4-mini` |
| Tokens per LLM call (live) | ≈2 900 in · 177 out | `llm_usage` |
| Real AEOS cycle duration | p50 86 s · p95 408 s | `scripts/runtime_bench.py` note (219 real cycles) |
| Browser session memory | ≈650–700 MB per active session | `scripts/browser_load_test.py` (P0-8) |
| HTTP through caddy→nginx→api | p95 0.17 s at 20 concurrent, 257 req/s | `scripts/load_smoke.py` (P1-13) |

## Go/No-Go thresholds
| # | Area | Pass when |
|---|---|---|
| F1 | Functional/regression | every `verify_*.py` passes on PostgreSQL; suites needing live third-party credentials (real X account, paid captcha, live LLM output quality) are listed N/A with reason, never silently skipped |
| F2 | API contract | no route removed vs the pre-P0 route inventory unless documented; `verify_isolation` covers every protected route |
| S1 | Security | `verify_security`, `verify_agent_security`, `verify_isolation`, `verify_stealth`, adapters/observability redaction checks pass; gitleaks 0 findings; pip-audit 0 vulnerabilities outside the documented baseline |
| S2 | Accepted exceptions | each baseline CVE has a reason + upgrade path; Go requires the owner to accept them (open item, not auto-passed) |
| D1 | Data | `verify_database` (schema drift, SQLite→PG transfer with per-table sha256 equality, reverse transfer) passes; restore drill head + row counts equal the manifest |
| R1 | No duplicate external effect | crash-before/after/during action tests (`verify_workflows`, `verify_runtime`, `verify_checkpoints`) pass: 0 duplicate post/delete/interaction |
| R2 | Recovery | chaos scenarios (worker kill, Redis stop, PG restart, browser cut, Neo4j stop) pass; stale leases return to 0 |
| P1 | AEOS concurrency (synthetic representative cycle: real durable queue, real PG writes, LLM latency sampled from the live distribution, browser/MCP slots) at 10/25/50/100/200 concurrent cycles | error rate < 1 %; 0 lost and 0 duplicated jobs; runtime overhead vs the ideal (cycle time × waves) ≤ 25 %; queue lag p95 reported; no DB pool timeout; token cost reported |
| P2 | Playwright per node | 10/20/40 sessions: 0 errors; memory per session ≤ 1 GB; increase only if measured (already measured P0-8; re-run in this campaign) |
| P3 | Soak | ≥ 20 min continuous synthetic load: process RSS growth ≤ 10 % after warm-up; open DB connections and threads flat; 0 errors |
| DR1 | Disaster recovery | encrypted backup → isolated full restore → service healthy + login + data equal; measured RTO ≤ 30 min (proposed target, not yet owner-approved); RPO = backup cadence |
| O1 | Observability | `/metrics`, `/api/aeos/ops`, alerts evaluate on real data; no alert firing on a healthy system |
| X1 | Production | no change made to production, no production deploy (the deploy plan is a document only) |
