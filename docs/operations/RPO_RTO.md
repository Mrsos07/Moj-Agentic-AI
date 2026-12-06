# RPO / RTO — proposed targets (to be agreed with the owner before judging the recovery plan)

Status: **PROPOSED, not yet agreed**. The numbers below are what the current tooling can demonstrably meet; the owner
must confirm (or change) them before any restore drill is scored as pass/fail against them.

| Tier | Data | RPO (max data loss) | RTO (max downtime) | How it is met |
|---|---|---|---|---|
| 1 | PostgreSQL (all business data, jobs, memory, outbox, ledger, revocations, LLM usage, receipts) | 24 h with nightly `backup.sh`; **1 h** if run hourly via cron | 30 min | `pg_dump -Fc` + `restore.sh` (measured: 4 s restore for a 1 MB dump on staging; scale ~linearly) |
| 1 | Volumes: employee files, local secrets, X cookies, uploads, generated images | same as PostgreSQL (same run) | included above | `backend.tgz` |
| 1 | `.env` keys (JWT / ENCRYPTION / AGENT_SECURITY) | must never be lost — kept in the backup AND offline by the owner | — | without them encrypted cookies and audit chains are unreadable |
| 2 | Neo4j graph memory | 24 h (`--with-neo4j`, stops Neo4j for seconds) | 15 min | `neo4j.tgz`; the app keeps working without it (graph episodes queue as PENDING) |
| 3 | Qdrant vector index | rebuildable — no data of its own | 0 for service (PostgreSQL fallback search), full index ≈ minutes per 10k memories | `--with-qdrant` snapshot shortens rebuild; `memory_backfill.py --reconcile` rebuilds from PostgreSQL |
| — | Redis | none (cache only since P1-9) | 0 | refilled automatically |

## Evidence required to call the plan "working"
1. `scripts/restore_drill.sh <latest backup>` exits 0 (manifest checksums, decrypt, real restore into a disposable
   PostgreSQL, alembic head and row counts equal to the manifest, archives readable, env keys present).
2. Its `seconds.total` is below the agreed RTO for tier 1 (scaled to production size).
3. The backup age at the time of a simulated incident is below the agreed RPO (cron cadence).
4. CI runs the drill on every main build (`e2e` job) and weekly on the production backup location.

## Measured so far
- 2026-12-06, staging (masked data, schema 0005, encrypted): backup 11 s; drill total 13–15 s (decrypt 9 s,
  pg_restore 4 s); head and row counts matched; tampered file and wrong passphrase both stopped before any change.
