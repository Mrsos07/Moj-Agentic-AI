# Staging that mirrors production

Same `docker-compose.yml`, same images, same roles — only the project name, ports, secrets and data differ.

```bash
git clone <repo> moj-staging && cd moj-staging && git checkout <release-commit>
python scripts/ci_env.py > .env                       # fresh random secrets, no LLM key, no X cookies
printf 'HTTP_PORT=18080\nHTTPS_PORT=18443\nBACKEND_LOCAL_PORT=18000\nFRONTEND_LOCAL_PORT=18081\n' >> .env
touch deploy/prometheus/metrics_token
docker compose -p moj-staging up -d --build --wait
docker compose -p moj-staging exec -T -e MOJ_USER_PASSWORD='…' backend python scripts/create_user.py --email admin@example.com --role admin
```

Data: either empty, or a production backup restored with `scripts/restore.sh` after masking personal data
(`scripts/mask_sqlite.py` for legacy SQLite files). Never copy production `.env` keys or X cookies into staging.

Checks per release: see RELEASE_CHECKLIST.md (smoke, load smoke, chaos, backup + restore drill).
The CI `e2e` job runs exactly this stack on every main build with throw-away secrets.
