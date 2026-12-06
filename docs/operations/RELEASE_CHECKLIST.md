# Release checklist

## Before merging to main
- [ ] CI green on the PR: lint, secrets, deps (no NEW vulnerability vs `ci/pip-audit-baseline.txt`), test
      (migrations up/down/up + verify suite), frontend build, images (Trivy: no fixable CRITICAL, SBOM attached).
- [ ] New behaviour that can hurt production is behind a feature flag (`app/core/feature_flags.py`), default OFF or
      a small percentage, with a stated owner.
- [ ] Migration: reversible (`downgrade` implemented) and, if it rewrites data, a note in the PR on the restore path.
- [ ] New env variables are in `.env.docker.example` with a safe default and in `دليل_الدوكر.txt` if required.
- [ ] No secret in the diff (`publish.ps1` and the CI gitleaks job both enforce it).

## Staging (same images and compose as production — see STAGING.md)
- [ ] `docker compose -p moj-staging up -d --build --wait` with the release commit.
- [ ] `scripts/staging_smoke.py` and `scripts/load_smoke.py` pass through caddy → nginx → api.
- [ ] `bash scripts/chaos.sh …` passes (worker kill, Redis down, PostgreSQL restart, browser cut, Neo4j down).
- [ ] `scripts/backup.sh` + `scripts/restore_drill.sh` pass on staging data.

## Production
- [ ] `BACKUP_PASSPHRASE=… ./scripts/backup.sh /mnt/backups` immediately before; note the backup folder and commit.
- [ ] `git pull --ff-only && docker compose up -d --build --wait`.
- [ ] `curl -fsS http://127.0.0.1:8000/health/ready`, log in, `GET /api/aeos/ops` shows no new alert.
- [ ] Watch for 30 min: error rate, p95, queue lag, DLQ (Grafana "Moj — Operations" or `/api/aeos/ops`).
- [ ] Rollback trigger agreed in advance: any critical alert or 5xx rate > 5 % for 5 min → RUNBOOK section 1/2.
