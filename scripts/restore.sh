#!/usr/bin/env bash
# ════════════════════════════════════════════════════════════════
# استعادة نسخة scripts/backup.sh — تستبدل البيانات الحالية بالكامل:
#
#   ./scripts/restore.sh ./backups/moj-20261110-030000
#   ./scripts/restore.sh ./backups/moj-20261110-030000 --yes     ← بلا سؤال (تمرين استعادة آلي)
#
# يحتاج أن تكون الحاويات أُنشئت مرة (docker compose up -d) حتى توجد الأحجام.
# النسخة المشفّرة (*.enc) تحتاج BACKUP_PASSPHRASE (أو BACKUP_PASSPHRASE_FILE).
# الترتيب: فحص بصمات manifest قبل لمس أي شيء ← فك التشفير لمجلد مؤقت ← إيقاف **كل** أدوار التطبيق
# (backend/worker/scheduler/browser/identity — منذ القسم 7 كلها تكتب) ← الأحجام ← PostgreSQL ← Neo4j ← Qdrant
# (لقطة إن وُجدت، وإلا مصالحة من PG) ← إبطال الموافقات ← تشغيل.
# ════════════════════════════════════════════════════════════════
set -euo pipefail
cd "$(dirname "$0")/.."
# python3 على لينكس؛ على ويندوز python3 اسم مستعار لمتجر مايكروسوفت فقط
PY=python3; "$PY" -c "" 2>/dev/null || PY=python
# مسار يفهمه Python: على Git Bash يحوّل /c/... إلى C:/... (لا أثر على لينكس)
pypath() { if command -v cygpath >/dev/null 2>&1; then cygpath -m "$1"; else printf "%s" "$1"; fi; }

SRC="${1:?حدّد مجلد النسخة: ./scripts/restore.sh ./backups/moj-...}"
YES=0
[ "${2:-}" = "--yes" ] && YES=1
SRC=$(cd "$SRC" && pwd)
APP_ROLES="backend worker scheduler browser identity"

PASS="${BACKUP_PASSPHRASE:-}"
if [ -z "$PASS" ] && [ -n "${BACKUP_PASSPHRASE_FILE:-}" ]; then PASS=$(cat "$BACKUP_PASSPHRASE_FILE"); fi

if [ -f "$SRC/manifest.json" ]; then
  echo "▶ فحص بصمات الملفات (manifest.json)…"
  "$PY" - "$(pypath "$SRC")" <<'PY' || { echo "❌ النسخة تالفة أو ناقصة — لم يُلمس شيء"; exit 1; }
import hashlib, json, sys, pathlib
src = pathlib.Path(sys.argv[1]); m = json.loads((src / "manifest.json").read_text())
bad = [n for n, meta in m["files"].items()
       if not (src / n).exists() or hashlib.sha256((src / n).read_bytes()).hexdigest() != meta["sha256"]]
print("   head", m.get("alembic_head"), "commit", m.get("git_commit"), "encrypted", m.get("encrypted"))
if bad:
    print("   mismatch:", bad)
sys.exit(1 if bad else 0)
PY
fi

WORK="$SRC"
if ls "$SRC"/*.enc >/dev/null 2>&1; then
  [ -n "$PASS" ] || { echo "❌ النسخة مشفّرة: اضبط BACKUP_PASSPHRASE"; exit 1; }
  WORK=$(mktemp -d)
  trap 'rm -rf "$WORK"' EXIT
  chmod 700 "$WORK"
  echo "▶ فك التشفير إلى مجلد مؤقت…"
  for f in "$SRC"/*.enc; do
    docker run --rm -i -e P="$PASS" alpine:3.20 sh -c 'apk add -q --no-cache openssl >/dev/null && \
      openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -pass env:P' < "$f" > "$WORK/$(basename "${f%.enc}")" \
      || { echo "❌ عبارة المرور خاطئة أو الملف تالف: $(basename "$f")"; exit 1; }
  done
fi

MOUNT="$WORK"
# Git Bash على ويندوز يحوّل مسارات الحاوية (/backup) لمسارات ويندوز؛ لا أثر على لينكس
if command -v cygpath >/dev/null 2>&1; then export MSYS_NO_PATHCONV=1; MOUNT=$(cygpath -m "$WORK"); fi
[ -f "$WORK/backend.tgz" ] || { echo "❌ لا يوجد backend.tgz"; exit 1; }
[ -s "$WORK/postgres.dump" ] || { echo "❌ يلزم postgres.dump. استخدم ترحيل SQLite للنسخ القديمة."; exit 1; }

BACKEND=$(docker compose ps -aq backend)
[ -n "$BACKEND" ] || { echo "❌ حاوية backend غير موجودة — شغّل docker compose up -d مرة أولاً"; exit 1; }

if [ "$YES" != 1 ]; then
  read -r -p "⚠️ ستُستبدل كل بيانات موج الحالية بهذه النسخة. اكتب نعم للمتابعة: " ok
  ok=${ok%$'\r'}
  [ "$ok" = "نعم" ] || [ "$ok" = "yes" ] || { echo "أُلغيت الاستعادة"; exit 1; }
fi
T0=$(date +%s)

docker compose up -d postgres >/dev/null
ready=0
for _ in $(seq 1 30); do
  if docker compose exec -T postgres sh -c 'pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"' >/dev/null 2>&1; then ready=1; break; fi
  sleep 2
done
[ "$ready" = 1 ] || { echo "❌ PostgreSQL غير جاهز"; exit 1; }
catalog=$(docker compose exec -T postgres pg_restore --list < "$WORK/postgres.dump")
for table in 'xsuite scheduled_posts' 'timeline x_timeline_tweets' 'agent_security audit'; do
  grep -Fq " TABLE $table " <<< "$catalog" || { echo "❌ نسخة PostgreSQL قديمة أو ناقصة؛ راجع إجراء الترحيل"; exit 1; }
done

echo "▶ إيقاف كل أدوار التطبيق ($APP_ROLES)…"
# shellcheck disable=SC2086
docker compose stop $APP_ROLES >/dev/null 2>&1 || true

# اسم الحجم المركّب على مسار ما في أي خدمة تملكه (منذ القسم 7 الكوكيز على browser/worker لا على backend)
vol() {  # vol <container-path> <service...>
  local target="$1"; shift
  local svc cid name
  for svc in "$@"; do
    cid=$(docker compose ps -aq "$svc" 2>/dev/null | head -1)
    [ -n "$cid" ] || continue
    name=$(docker inspect "$cid" --format "{{range .Mounts}}{{if eq .Destination \"$target\"}}{{.Name}}{{end}}{{end}}")
    [ -n "$name" ] && { echo "$name"; return; }
  done
}
VOLS=()
for spec in "/app/data:backend worker browser scheduler identity" "/app/app/x/cookies:browser worker backend" \
            "/app/static/uploads:backend browser worker" "/app/app/identity/static/generated:identity backend"; do
  # shellcheck disable=SC2086
  n=$(vol "${spec%%:*}" ${spec#*:})
  [ -n "$n" ] || { echo "❌ لا خدمة تركّب ${spec%%:*}"; exit 1; }
  VOLS+=(-v "$n:${spec%%:*}")
done

echo "▶ استعادة أحجام التطبيق…"
docker run --rm "${VOLS[@]}" -v "$MOUNT":/backup:ro alpine:3.20 sh -c '
  set -e
  for d in /app/data /app/app/x/cookies /app/static/uploads /app/app/identity/static/generated; do
    find "$d" -mindepth 1 -delete
  done
  tar xzf /backup/backend.tgz -C /
  chown -R 1000:1000 /app/data /app/app/x/cookies /app/static/uploads /app/app/identity/static/generated'

docker compose exec -T postgres sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists --no-owner --single-transaction' < "$WORK/postgres.dump"

if [ -f "$WORK/neo4j.tgz" ]; then
  NEO4J=$(docker compose ps -aq neo4j)
  echo "▶ استعادة ذاكرة الرسم…"
  docker compose stop neo4j >/dev/null
  docker run --rm --volumes-from "$NEO4J" -v "$MOUNT":/backup:ro alpine:3.20 sh -c '
    set -e; find /data -mindepth 1 -delete; tar xzf /backup/neo4j.tgz -C /'
  docker compose start neo4j >/dev/null
fi

echo "▶ إبطال الموافقات السابقة (سجل الأمان يُتحقق من سلسلته)…"
docker compose run --rm --no-deps -T backend python -c "
from app.aeos.security import ledger
with ledger.transaction() as db:
    ledger.verify_chain(db)
    db.execute('DELETE FROM grants')
    ledger.audit(db, 'restore', None, 'approvals', 'invalidated')"

if [ -f "$WORK/qdrant.snapshot" ]; then
  echo "▶ استعادة لقطة فهرس المتجهات…"
  docker compose run --rm --no-deps -T -v "$MOUNT":/backup:ro backend python - <<'PY'
import os, urllib.request
base, key = os.environ["QDRANT_URL"].rstrip("/"), os.environ.get("QDRANT_API_KEY", "")
body = open("/backup/qdrant.snapshot", "rb").read()
req = urllib.request.Request(base + "/snapshots/upload?priority=snapshot", data=body, method="POST",
                             headers={"Content-Type": "application/octet-stream", **({"api-key": key} if key else {})})
print(urllib.request.urlopen(req, timeout=1800).status)
PY
fi
echo "▶ مصالحة فهرس الذاكرة مع PostgreSQL (المرجع)…"
docker compose run --rm --no-deps -T backend python scripts/memory_backfill.py --reconcile || \
  echo "⚠️ المصالحة لم تكتمل الآن — يكملها عامل الفهرسة تلقائياً (PostgreSQL يخدم البحث حتى ذلك)"

echo "▶ تشغيل أدوار التطبيق…"
# shellcheck disable=SC2086
docker compose up -d $APP_ROLES >/dev/null
echo "✅ اكتملت الاستعادة في $(( $(date +%s) - T0 ))s. تابع: docker compose ps   و   docker compose logs -f backend"
