# Final acceptance campaign — main (2026-12-06)

Criteria were fixed before testing in [ACCEPTANCE_CRITERIA.md](ACCEPTANCE_CRITERIA.md). Raw evidence (JSON/logs) is in
`backups/acceptance/` on the test machine (gitignored: may contain environment details).

## 16.1 Functional & regression
- Full suite on PostgreSQL (`scripts/run_verify.py`, 45 files): first run **38/45**. The 7 failures were analysed;
  fixes are in this commit, and a re-run of the affected suites passed **11/11** → **45/45**.

| Failure | Cause | Fix |
|---|---|---|
| verify_llm_providers | the coordinator's LLM-gateway wrapper (P1-10) hid client attributes (`base_url`) | `_GatewayClient.__getattr__` forwards to the real client |
| verify_x_control (hung 920 s) | **real bug**: CloakBrowser seat released twice (close + disconnect) raised on a closed file; the seat lock then blocked | `_release_seat` idempotent |
| verify_stealth | CloakBrowser now runs on this machine, so it is the default; the test checks the Patchright launcher | test pins `X_BROWSER_ENGINE=patchright` explicitly |
| verify_graph_memory | **real bug**: Graphiti digest file shared by every graph DB in the same folder → a new DB treated episode 1 as duplicate | digest file named after its DB (legacy file still read) |
| verify_interaction | `tool_use` assumed `server.cfg` is a dict (crash on other server objects); fixture also allowed research servers | type-safe lookup; fixture `has()=False`; NAWAH read tools allowed, employee scoping still asserted |
| verify_media_brief | test watched the pre-P0-6 direct dispatch; campaigns now go through durable workflows | test asserts the workflow steps |
| verify_agent_sandbox | compose requires `QDRANT_API_KEY` since P0-5 | test provides throw-away values |
- API contract: route inventory pre-P0 (`c377fb88`) 136 → now 171: **0 removed**, 35 added (all documented in AGENTS.md).

## 16.2 Security
`verify_security`, `verify_agent_security`, `verify_isolation` (every protected route 401/403 without token, IDOR,
cross-tenant), `verify_stealth`, `verify_adapters` (approval policies, receipts, redaction), `verify_observability`
(log redaction), `verify_frontend_ops` (approval digest binding, owner isolation), prompt-injection/data-isolation
checks inside the memory and coordinator suites: **pass**. gitleaks (working tree): **no leaks**. pip-audit: **0
vulnerabilities outside the documented baseline** (56 accepted pending upgrades — RISKS.md #1, owner decision).

## 16.3 Data & memory
`verify_database` (schema drift on PG/SQLite, SQLite→PG transfer with per-table sha256, reverse transfer, resume),
`verify_memory*` (lifecycle, Qdrant + PG fallback hybrid retrieval Arabic/English, outbox/DLQ/reconcile, deletion
propagation), `verify_memory_context` (graph ingest PENDING/FAILED recovery), real Graphiti 15/15: **pass**.
Migration evidence: staging 2026-11-22 full cutover + reverse (row counts + sha256 equal); live cutover `bdaa3aad`;
live Qdrant backfill 176/176, 0 missing, 0 stale.

## 16.4 Reliability & distributed execution
`verify_runtime` (lease expiry, fencing, stale workers, retries/DLQ), `verify_checkpoints`, `verify_workflows` (crash
before/after/during the external call, duplicate callbacks, timeouts, cancel, compensation), `verify_services`
(drain, leader election, cross-process state), `verify_realtime` (two replicas, LISTEN cut, Redis down/restart),
`verify_llm_gateway` (429/5xx, breaker, fallback), `verify_browser_pool` (crash, timeout), `verify_frontend_ops`
(WebSocket disconnect → auto-reconnect): **pass**. Full-stack chaos (P1-13, isolated compose, all roles): worker
SIGKILL, Redis stop, PostgreSQL restart, browser network cut, Neo4j stop → **all passed**. Capacity + soak: **0
duplicated runs in 2 900+ cycles**.

## 16.5 Performance & capacity
See [CAPACITY_REPORT.md](CAPACITY_REPORT.md). **200 concurrent cycles: 200/200, 0 lost, 0 duplicated, 0 errors**,
cycle p95 45.7 s vs ideal ≈ 11 s in ONE worker process (overhead 50 % > the 25 % criterion — bottleneck documented,
fix = horizontal workers). Production default LLM slots (4) cap throughput at ≈ 25 cycles/min per worker.
Soak 20 min: +4.1 % RSS, flat threads/connections, 0 errors. Playwright 10/20/40: 0 errors, ≈ 650 MB/session.

## 16.6 Disaster recovery
Isolated full stack (P1-13, same scripts): encrypted backup incl. Neo4j 21 s; restore drill 16 s (head/row counts/
schemas/archives/env keys equal); real `restore.sh` 17–18 s then login + WS OK without manual steps; tampered file
and wrong passphrase stop before any change. Measured RTO ≪ 30 min (proposed); RPO = backup cadence.

## 17. Go / No-Go
| Condition | Result |
|---|---|
| Unit, integration, E2E, critical security tests pass | ✅ 45/45 suites + E2E/chaos stack |
| No unhandled critical/high vulnerability | ⚠️ 0 new; 56 baseline items **need the owner's approval** (RISKS #1) |
| Data migration without loss, documented, with restore plan | ✅ |
| No duplicate external action on retry/crash | ✅ |
| Isolation users/agents/chats/memory/browsers proven | ✅ |
| Recovery of tasks/campaigns/messages/memory proven | ✅ |
| Cost/resource/queue/error monitoring works | ✅ `/metrics`, `/api/aeos/ops`, alerts (none firing on the healthy live system) |
| 200 concurrent cycles documented with real results | ✅ correctness met; ⚠️ latency criterion not met in one process — cause and sizing documented |
| Backup, restore, rollback tested | ✅ |
| No direct production change, no production deploy | ✅ (live DB untouched in this campaign; deploy plan is a document) |

**Recommendation: conditional GO** once the owner (1) accepts or schedules the vulnerability baseline, (2) approves
RPO/RTO, and (3) sizes workers per CAPACITY_REPORT.md §5. Deliverables: ARCHITECTURE.md, CAPACITY_REPORT.md,
RISKS.md, PRODUCTION_DEPLOY_PLAN.md, docs/operations/ (runbooks), deploy/ (dashboards, alerts).
