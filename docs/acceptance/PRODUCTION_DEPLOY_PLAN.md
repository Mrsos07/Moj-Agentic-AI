# Production deployment plan — NOT executed

Prepared on 2026-12-06 for review. Nothing below has been run against production. Each gate needs a named approver.

## 0. Preconditions (approver: owner)
- [ ] Acceptance report reviewed; open items in RISKS.md accepted or scheduled (especially the vulnerability baseline and RPO/RTO targets).
- [ ] Maintenance window announced (expected downtime ≤ 30 min: migration + role restart).
- [ ] `BACKUP_PASSPHRASE` stored in the password manager; off-server backup location ready.
- [ ] Production `.env` reviewed against `.env.docker.example` (new optional keys only; required: `QDRANT_API_KEY`,
      `POSTGRES_PASSWORD`, `NEO4J_PASSWORD`, JWT/ENCRYPTION/AGENT_SECURITY keys unchanged).

## 1. Freeze and back up (approver: operator)
```bash
cd /opt/moj && git fetch && git log --oneline HEAD..origin/main          # review what will be deployed
export BACKUP_PASSPHRASE_FILE=/root/.moj-backup-pass
./scripts/backup.sh /opt/moj/backups --with-neo4j --with-qdrant
./scripts/restore_drill.sh /opt/moj/backups/moj-<stamp>                 # must print "ok": true
git rev-parse --short HEAD > /opt/moj/backups/previous-commit.txt
```

## 2. Staging rehearsal with the exact commit (approver: operator)
Follow docs/operations/STAGING.md and RELEASE_CHECKLIST.md: smoke, load smoke, chaos, backup + restore drill.

## 3. Deploy (approver: owner present)
```bash
git pull --ff-only
docker compose build
docker compose up -d postgres && docker compose run --rm migrate          # alembic upgrade head (0012_llm_usage)
docker compose up -d --wait                                               # api, worker, scheduler, browser, identity
docker compose exec -T backend python scripts/memory_backfill.py --reconcile
```

## 4. Verify (approver: operator; 30 min watch)
- `curl -fsS http://127.0.0.1:8000/health/ready` on every role; `docker compose ps` all healthy.
- Log in, open a chat, the execution log, approvals and usage drawers.
- `GET /api/aeos/ops`: no alert firing; queue lag ≈ 0; instances: api/workers/scheduler/browser/identity present.
- One supervised X read through an employee (no write) — confirms the browser engine (CloakBrowser or Patchright).

## 5. Rollback triggers and steps
Trigger: any critical alert, 5xx > 5 % for 5 min, failed login, or the owner's call.
1. Code only: `git checkout $(cat /opt/moj/backups/previous-commit.txt) && docker compose up -d --build`.
2. Schema: `docker compose run --rm --no-deps backend alembic downgrade <previous head>` (tested in CI).
3. Data: `./scripts/restore.sh /opt/moj/backups/moj-<stamp>` (measured 17–18 s on the full test stack).
Record the incident and the decision in docs/operations/RUNBOOK.md history.
