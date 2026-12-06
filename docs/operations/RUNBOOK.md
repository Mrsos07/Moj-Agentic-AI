# Runbook — rollback, restore, incidents

All commands run on the server from the project folder. Keep `BACKUP_PASSPHRASE` in a password manager, never in git.

## 0. Before every release
Follow [RELEASE_CHECKLIST.md](RELEASE_CHECKLIST.md). The two things that make rollback possible:
`./scripts/backup.sh /mnt/backups` right before deploying, and noting the current commit (`git rev-parse --short HEAD`).

## 1. Roll back code only (no schema change in the release)
```bash
git checkout <previous-commit>
docker compose up -d --build
docker compose ps            # every service healthy
curl -fsS http://127.0.0.1:8000/health/ready
```

## 2. Roll back a release that ran a migration
Alembic downgrades are tested in CI (upgrade → downgrade -1 → upgrade). Prefer a downgrade over a restore when no
data was written that the old code cannot read:
```bash
docker compose stop backend worker scheduler browser identity
docker compose run --rm --no-deps backend alembic downgrade <previous_revision>
git checkout <previous-commit> && docker compose up -d --build
```
If the downgrade is not safe (data written in the new shape), restore the pre-release backup (section 3).

## 3. Restore from backup (data loss up to the backup age)
```bash
export BACKUP_PASSPHRASE='…'                   # only for encrypted backups
./scripts/restore_drill.sh /mnt/backups/moj-YYYYMMDD-HHMMSS   # proves the backup is restorable, touches nothing
./scripts/restore.sh       /mnt/backups/moj-YYYYMMDD-HHMMSS   # replaces everything (asks for confirmation)
```
`restore.sh` verifies checksums first, stops every app role, restores volumes + PostgreSQL (+ Neo4j / Qdrant if in
the backup), re-verifies the security audit chain, invalidates old approvals, reconciles the memory index and
starts the roles. After it: `docker compose ps`, log in, open the ops dashboard (`GET /api/aeos/ops`).

## 4. Incidents — first look
| Symptom | Look at | Typical action |
|---|---|---|
| Alert `StaleLeases` / `QueueLagHigh` | `/api/aeos/ops` → queue, instances | restart `worker`; leases are reclaimed automatically |
| Alert `JobsDeadLettered` | `/api/aeos/diagnose/<job_id>` | fix the cause, then retry from the UI / workflow API |
| Alert `CircuitOpen` | `/api/aeos/adapters`, `/api/aeos/llm-usage` | provider outage: wait, or set `LLM_FALLBACK_MODELS` |
| Alert `NoWorkers` / `InstanceDown` | `docker compose ps`, `/api/aeos/services` | `docker compose up -d worker` |
| Alert `RedisDown` | — | app keeps working (cache only); `docker compose start redis` |
| Alert `QdrantDown` / `MemoryIndexingFailed` | `/api/aeos/memory-index` | search falls back to PostgreSQL; `memory_backfill.py --reconcile` after recovery |
| Alert `BrowserPoolSaturated` | `/api/aeos/browser-pool` | raise `BROWSER_POOL_SIZE` **with** `BROWSER_MEMORY_LIMIT` |
| One user request "lost" | `/api/aeos/diagnose/<task or workflow id>` | timeline: request → jobs → actions → LLM → notification |

## 5. Turning a feature off without a deploy
`PUT /api/aeos/flags/<name>` with `{"value": false}` (or `"25%"` for a partial rollout, `null` to clear).
Takes effect in every process within ~5 s and is written to the audit log. List: `GET /api/aeos/flags`.

## 6. Chaos drill (staging / CI only — never production)
`bash scripts/chaos.sh --base http://<staging> --email <admin> --password <…>` kills a worker, stops Redis,
restarts PostgreSQL, cuts the browser container off the network and stops Neo4j, asserting service continues and
recovers each time.
