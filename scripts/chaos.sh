#!/usr/bin/env bash
# ════════════════════════════════════════════════════════════════
# Chaos tests against a running compose stack (CI e2e job, or staging — NEVER production):
#
#   bash scripts/chaos.sh --base http://127.0.0.1:80 --email admin@example.com --password '…'
#
# Each scenario breaks ONE thing, asserts the rest of the system keeps serving, restores it, and asserts recovery:
#   1 worker killed (SIGKILL)       → API stays ready; worker comes back healthy; no stale leases left
#   2 Redis stopped                 → login + authenticated reads still work (Redis is cache only)
#   3 PostgreSQL restarted          → readiness may drop, then recovers by itself; login works after
#   4 browser container cut off     → API stays ready; browser-pool call fails fast (no hang); recovers on reconnect
#   5 Neo4j stopped                 → API stays ready; ops reports neo4j_up=false; recovers
# LLM-provider and Graphiti failures are covered deterministically by verify_llm_gateway.py / verify_memory_context.py.
# Exit 0 = every scenario passed. Prints one line per check.
# ════════════════════════════════════════════════════════════════
set -euo pipefail
cd "$(dirname "$0")/.."
PY=python3; "$PY" -c "" 2>/dev/null || PY=python

BASE="http://127.0.0.1:80"; EMAIL=""; PASSWORD=""
while [ $# -gt 0 ]; do
  case "$1" in
    --base) BASE="$2"; shift 2 ;;
    --email) EMAIL="$2"; shift 2 ;;
    --password) PASSWORD="$2"; shift 2 ;;
    *) echo "unknown arg $1"; exit 2 ;;
  esac
done
[ -n "$EMAIL" ] && [ -n "$PASSWORD" ] || { echo "need --email and --password (an admin on THIS test stack)"; exit 2; }
FAILS=0

http() {  # http <path> [auth] → prints status code
  "$PY" - "$BASE" "$1" "${2:-}" "$EMAIL" "$PASSWORD" <<'PY'
import sys, httpx
base, path, auth, email, pw = sys.argv[1:6]
try:
    with httpx.Client(base_url=base, timeout=15) as c:
        h = {}
        if auth:
            r = c.post("/api/auth/login", json={"email": email, "password": pw})
            if r.status_code != 200:
                print(f"login-{r.status_code}"); sys.exit(0)
            h = {"Authorization": "Bearer " + r.json()["access_token"]}
        print(c.get(path, headers=h).status_code)
except Exception as e:  # noqa: BLE001
    print(type(e).__name__)
PY
}
ops() {  # ops <gauge path a.b> → value from /api/aeos/ops
  "$PY" - "$BASE" "$1" "$EMAIL" "$PASSWORD" <<'PY'
import sys, httpx
base, key, email, pw = sys.argv[1:5]
with httpx.Client(base_url=base, timeout=20) as c:
    t = c.post("/api/auth/login", json={"email": email, "password": pw}).json()["access_token"]
    g = c.get("/api/aeos/ops", headers={"Authorization": "Bearer " + t}).json()["gauges"]
for k in key.split("."):
    g = g.get(k) if isinstance(g, dict) else None
print(g)
PY
}
check() { if [ "$2" = "$3" ]; then echo "  ✅ $1"; else echo "  ❌ $1 (got $2, want $3)"; FAILS=$((FAILS + 1)); fi; }
wait_for() {  # wait_for <seconds> <cmd...> — until cmd prints 200
  local end=$(( $(date +%s) + $1 )); shift
  while [ "$(date +%s)" -lt "$end" ]; do [ "$("$@")" = "200" ] && { echo 200; return; }; sleep 3; done
  "$@"
}
healthy() { docker compose ps --format '{{.Service}} {{.Health}}' | awk -v s="$1" '$1==s{print $2}'; }
wait_healthy() { local end=$(( $(date +%s) + $2 )); while [ "$(date +%s)" -lt "$end" ]; do [ "$(healthy "$1")" = healthy ] && return 0; sleep 3; done; return 1; }

echo "0) baseline"
check "API ready" "$(http /health/ready)" 200
check "authenticated read" "$(http /api/aeos/agents auth)" 200

echo "1) worker killed"
docker compose kill -s SIGKILL worker >/dev/null
check "API still ready with the worker dead" "$(http /health/ready)" 200
check "reads still served" "$(http /api/aeos/agents auth)" 200
docker compose up -d worker >/dev/null
if wait_healthy worker 180; then check "worker back healthy" ok ok; else check "worker back healthy" no ok; fi
sleep 5
check "no stale leases after recovery" "$(ops stale_leases)" 0

echo "2) Redis stopped (cache only)"
docker compose stop redis >/dev/null
check "login + authenticated read without Redis" "$(http /api/aeos/agents auth)" 200
check "API ready without Redis" "$(http /health/ready)" 200
docker compose start redis >/dev/null
wait_healthy redis 60 || true
check "ops sees Redis again" "$(sleep 20; ops redis.up)" True

echo "3) PostgreSQL restarted"
docker compose restart postgres >/dev/null
check "readiness recovers by itself" "$(wait_for 120 http /health/ready)" 200
check "login works after the restart" "$(wait_for 60 http /api/aeos/agents auth)" 200

echo "4) browser container cut off the network"
NET=$(docker inspect "$(docker compose ps -q browser)" --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}' | awk '{print $1}')
docker network disconnect "$NET" "$(docker compose ps -q browser)"
T0=$(date +%s)
code=$(http /api/aeos/browser-pool auth)
check "browser-pool status answers (X Suite error inside, not a hang)" "$code" 200
check "…within 30 s" "$([ $(( $(date +%s) - T0 )) -le 30 ] && echo yes || echo no)" yes
check "API still ready without the browser" "$(http /health/ready)" 200
docker network connect "$NET" "$(docker compose ps -q browser)"
if wait_healthy browser 120; then check "browser healthy after reconnect" ok ok; else check "browser healthy after reconnect" no ok; fi

echo "5) Neo4j stopped (graph memory)"
docker compose stop neo4j >/dev/null
check "API ready without Neo4j" "$(http /health/ready)" 200
check "ops reports neo4j down" "$(sleep 12; ops neo4j_up)" False
docker compose start neo4j >/dev/null
wait_healthy neo4j 180 || true
check "ops reports neo4j up again" "$(sleep 12; ops neo4j_up)" True

echo
[ "$FAILS" = 0 ] && echo "✅ chaos: all scenarios passed" || echo "❌ chaos: $FAILS check(s) failed"
exit "$FAILS"
