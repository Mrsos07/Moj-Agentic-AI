#!/usr/bin/env bash
# ════════════════════════════════════════════════════════════════
# تمرين استعادة فعلي لا يلمس الإنتاج:
#
#   ./scripts/restore_drill.sh ./backups/moj-20261206-030000
#
# 1) يفحص بصمات manifest.json  2) يفك التشفير لمجلد مؤقت (BACKUP_PASSPHRASE)  3) يستعيد postgres.dump في PostgreSQL
# مؤقت (الصورة نفسها، حاوية moj-drill-pg بلا منفذ خارجي)  4) يقارن head الترحيل وعدد صفوف الجداول الأساسية بما في
# manifest  5) يفحص سلامة أرشيفات الأحجام وNeo4j ولقطة Qdrant  6) يحذف كل شيء ويطبع تقريراً JSON بزمن كل خطوة —
# زمن الاستعادة المقيس هو الدليل على RTO (docs/operations/RPO_RTO.md). رمز الخروج 0 = النسخة قابلة للاستعادة.
# ════════════════════════════════════════════════════════════════
set -euo pipefail
cd "$(dirname "$0")/.."
# python3 على لينكس؛ على ويندوز python3 اسم مستعار لمتجر مايكروسوفت فقط
PY=python3; "$PY" -c "" 2>/dev/null || PY=python
# مسار يفهمه Python: على Git Bash يحوّل /c/... إلى C:/... (لا أثر على لينكس)
pypath() { if command -v cygpath >/dev/null 2>&1; then cygpath -m "$1"; else printf "%s" "$1"; fi; }

SRC="${1:?حدّد مجلد النسخة}"
SRC=$(cd "$SRC" && pwd)
IMAGE="${DRILL_PG_IMAGE:-postgres:18.7-alpine}"
NAME="moj-drill-pg-$$"
PASS="${BACKUP_PASSPHRASE:-}"
if [ -z "$PASS" ] && [ -n "${BACKUP_PASSPHRASE_FILE:-}" ]; then PASS=$(cat "$BACKUP_PASSPHRASE_FILE"); fi
if command -v cygpath >/dev/null 2>&1; then export MSYS_NO_PATHCONV=1; fi
WORK=$(mktemp -d)
cleanup() { docker rm -f "$NAME" >/dev/null 2>&1 || true; rm -rf "$WORK"; }
trap cleanup EXIT
chmod 700 "$WORK"
now() { date +%s; }
T0=$(now)
declare -A STEP

[ -f "$SRC/manifest.json" ] || { echo "❌ لا manifest.json — نسخة قديمة لا يمكن التحقق منها"; exit 1; }
"$PY" - "$(pypath "$SRC")" <<'PY' || { echo "❌ بصمات لا تطابق manifest"; exit 1; }
import hashlib, json, pathlib, sys
src = pathlib.Path(sys.argv[1]); m = json.loads((src / "manifest.json").read_text())
bad = [n for n, meta in m["files"].items()
       if not (src / n).exists() or hashlib.sha256((src / n).read_bytes()).hexdigest() != meta["sha256"]]
if bad:
    print("mismatch:", bad)
sys.exit(1 if bad else 0)
PY
STEP[verify]=$(( $(now) - T0 ))

t=$(now)
for f in "$SRC"/*; do
  b=$(basename "$f")
  [ "$b" = "manifest.json" ] && continue
  if [ "${b%.enc}" != "$b" ]; then
    [ -n "$PASS" ] || { echo "❌ النسخة مشفّرة: اضبط BACKUP_PASSPHRASE"; exit 1; }
    docker run --rm -i -e P="$PASS" alpine:3.20 sh -c 'apk add -q --no-cache openssl >/dev/null && \
      openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -pass env:P' < "$f" > "$WORK/${b%.enc}" \
      || { echo "❌ فك التشفير فشل: $b"; exit 1; }
  else
    cp "$f" "$WORK/$b"
  fi
done
STEP[decrypt]=$(( $(now) - t ))
MOUNT="$WORK"
command -v cygpath >/dev/null 2>&1 && MOUNT=$(cygpath -m "$WORK")

t=$(now)
docker run -d --name "$NAME" -e POSTGRES_PASSWORD=drill -e POSTGRES_USER=moj -e POSTGRES_DB=moj \
  -e POSTGRES_INITDB_ARGS="--locale-provider=builtin --builtin-locale=C.UTF-8" -v "$MOUNT":/backup:ro "$IMAGE" >/dev/null
for _ in $(seq 1 60); do docker exec "$NAME" pg_isready -U moj -d moj >/dev/null 2>&1 && break; sleep 1; done
sleep 2
docker exec "$NAME" pg_restore -U moj -d moj --no-owner --exit-on-error /backup/postgres.dump
STEP[pg_restore]=$(( $(now) - t ))

HEAD=$(docker exec "$NAME" psql -U moj -d moj -tAc "select version_num from alembic_version" | tr -d '\r\n ')
COUNTS=$(docker exec -i "$NAME" psql -U moj -d moj -tA <<'SQL' | tr -d '\r' | paste -sd, -
select t || '=' || (xpath('/row/c/text()', query_to_xml(format('select count(*) as c from %I', t), false, true, '')))[1]::text
from unnest(array['users','ai_employees','agent_memories','execution_jobs','workflows','realtime_outbox']) t
where to_regclass(t) is not null order by t;
SQL
)
SCHEMAS=$(docker exec "$NAME" psql -U moj -d moj -tAc "select string_agg(nspname, ',' order by nspname) from pg_namespace where nspname in ('public','xsuite','timeline','agent_security')" | tr -d '\r\n ')

t=$(now)
docker run --rm -v "$MOUNT":/backup:ro alpine:3.20 sh -c '
  set -e
  tar tzf /backup/backend.tgz > /tmp/l
  grep -q "^app/data/" /tmp/l
  echo "backend_files=$(wc -l < /tmp/l)"
  [ ! -f /backup/neo4j.tgz ] || { tar tzf /backup/neo4j.tgz >/dev/null && echo neo4j=ok; }
  [ ! -f /backup/qdrant.snapshot ] || { [ -s /backup/qdrant.snapshot ] && echo qdrant=ok; }
  [ ! -f /backup/env.backup ] || { grep -q "^JWT_SECRET_KEY=" /backup/env.backup && grep -q "^ENCRYPTION_KEY=" /backup/env.backup && echo env_keys=ok; }' > "$WORK/archives.txt"
STEP[archives]=$(( $(now) - t ))

"$PY" - "$(pypath "$SRC/manifest.json")" "$HEAD" "$COUNTS" "$SCHEMAS" "$(pypath "$WORK/archives.txt")" "$(( $(now) - T0 ))" \
  "${STEP[verify]}" "${STEP[decrypt]}" "${STEP[pg_restore]}" "${STEP[archives]}" <<'PY'
import json, sys
m = json.load(open(sys.argv[1]))
head, counts, schemas, arch = sys.argv[2], sys.argv[3], sys.argv[4], open(sys.argv[5]).read().split()
total, sv, sd, sp, sa = map(int, sys.argv[6:11])
checks = {
    "alembic_head_matches": head == m.get("alembic_head"),
    "row_counts_match": counts == m.get("row_counts"),
    # xsuite/timeline/agent_security arrived in 0006_postgres_stores; an older backup legitimately lacks them
    "all_schemas_present": schemas == ("agent_security,public,timeline,xsuite" if head >= "0006" else "public"),
    "backend_archive_ok": any(a.startswith("backend_files=") for a in arch),
    "env_has_keys": ("env_keys=ok" in arch) or "env.backup" not in "".join(m["files"]),
}
report = {"backup_created": m.get("created"), "alembic_head": head, "row_counts": counts, "archives": arch,
          "checks": checks, "seconds": {"verify": sv, "decrypt": sd, "pg_restore": sp, "archives": sa, "total": total},
          "ok": all(checks.values())}
print(json.dumps(report, ensure_ascii=False, indent=1))
sys.exit(0 if report["ok"] else 1)
PY
