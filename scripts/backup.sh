#!/usr/bin/env bash
# ════════════════════════════════════════════════════════════════
# نسخة احتياطية لبيانات موج على الخادم (تُشغَّل من مجلد المشروع أو من أي مكان):
#
#   ./scripts/backup.sh                                ← إلى ./backups/moj-<التاريخ>
#   ./scripts/backup.sh /mnt/backups                   ← مجلد آخر
#   ./scripts/backup.sh /mnt/backups --with-neo4j      ← + ذاكرة الرسم (يوقف neo4j ثوانٍ)
#   ./scripts/backup.sh /mnt/backups --with-qdrant     ← + لقطة فهرس المتجهات (تختصر الاستعادة؛ يُعاد بناؤه من PG)
#
# المحتوى:
#   postgres.dump   كل مخططات PostgreSQL (المصدر الوحيد للحقيقة: المهام، الذاكرة، الصندوق الصادر، الحالة المشتركة،
#                   سجل الخدمات، الإبطال، سجل LLM، الإيصالات…)
#   backend.tgz     ملفات الموظفين والأسرار المحلية وكوكيز X ووسائط الحسابات والصور المولّدة
#   neo4j.tgz       (اختياري) ذاكرة الرسم
#   qdrant.snapshot (اختياري) فهرس المتجهات
#   env.backup      ملف .env (المفاتيح: JWT/التشفير/الأمان — بدونها لا تُقرأ الكوكيز المشفّرة)
#   manifest.json   sha256 وحجم كل ملف + head الترحيل + commit + عدد صفوف الجداول الأساسية
# Redis لا يُنسخ: منذ القسم 9 هو ذاكرة مؤقتة فقط (لا حالة دائمة فيه)، يُعاد ملؤه تلقائياً.
#
# التشفير: إن وُجد BACKUP_PASSPHRASE (أو BACKUP_PASSPHRASE_FILE) يُشفَّر كل ملف AES-256-CBC + PBKDF2
# (600k تكرار) ← *.enc ويُحذف الأصل، وmanifest يبقى مقروءاً (بلا أسرار) مع بصمات الملفات المشفّرة.
# بلا عبارة مرور: تحذير واضح — النسخة تحوي كوكيز جلسات X وأسراراً.
# الاحتفاظ: BACKUP_KEEP (افتراضي 14) أحدث نسخة في المجلد، والأقدم يُحذف.
# الاستعادة: scripts/restore.sh — والاختبار الفعلي للاستعادة: scripts/restore_drill.sh
# ════════════════════════════════════════════════════════════════
set -euo pipefail
cd "$(dirname "$0")/.."

DEST="./backups"
WITH_NEO4J=0
WITH_QDRANT=0
for a in "$@"; do
  case "$a" in
    --with-neo4j) WITH_NEO4J=1 ;;
    --with-qdrant) WITH_QDRANT=1 ;;
    --*) echo "❌ خيار غير معروف: $a"; exit 2 ;;
    *) DEST="$a" ;;
  esac
done

BACKEND=$(docker compose ps -q backend)
[ -n "$BACKEND" ] || { echo "❌ حاوية backend غير موجودة — شغّل النظام أولاً (docker compose up -d)"; exit 1; }

PASS="${BACKUP_PASSPHRASE:-}"
if [ -z "$PASS" ] && [ -n "${BACKUP_PASSPHRASE_FILE:-}" ]; then PASS=$(cat "$BACKUP_PASSPHRASE_FILE"); fi

umask 077
STAMP=$(date +%Y%m%d-%H%M%S)
OUT="$DEST/moj-$STAMP"
mkdir -p "$OUT"
OUT=$(cd "$OUT" && pwd)
MOUNT="$OUT"
# Git Bash على ويندوز يحوّل مسارات الحاوية (/backup) لمسارات ويندوز؛ لا أثر على لينكس
if command -v cygpath >/dev/null 2>&1; then export MSYS_NO_PATHCONV=1; MOUNT=$(cygpath -m "$OUT"); fi
T0=$(date +%s)

echo "▶ حفظ PostgreSQL بجميع مخططاته…"
docker compose exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$OUT/postgres.dump.partial"
test -s "$OUT/postgres.dump.partial"
mv "$OUT/postgres.dump.partial" "$OUT/postgres.dump"
HEAD=$(docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "select version_num from alembic_version"' | tr -d '\r\n ')
# عدد صفوف الجداول الأساسية الموجودة فعلاً (to_regclass: نسخة قديمة بلا جدول ما لا تفشل) — تمرين الاستعادة يقارن بها
COUNTS=$(docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tA' <<'SQL' | tr -d '\r' | paste -sd, -
select t || '=' || (xpath('/row/c/text()', query_to_xml(format('select count(*) as c from %I', t), false, true, '')))[1]::text
from unnest(array['users','ai_employees','agent_memories','execution_jobs','workflows','realtime_outbox']) t
where to_regclass(t) is not null order by t;
SQL
)

# اسم الحجم المركّب على مسار ما في أي خدمة تملكه (منذ القسم 7 لم تعد backend تركّب كل الأحجام: الكوكيز على browser/worker)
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

echo "▶ أرشفة أحجام التطبيق (البيانات، كوكيز X، الوسائط، الصور المولّدة)…"
docker run --rm "${VOLS[@]}" -v "$MOUNT":/backup alpine:3.20 \
  tar czf /backup/backend.tgz -C / \
  app/data app/app/x/cookies app/static/uploads app/app/identity/static/generated

if [ "$WITH_NEO4J" = "1" ]; then
  NEO4J=$(docker compose ps -q neo4j)
  echo "▶ ذاكرة الرسم: إيقاف neo4j مؤقتاً للنسخ المتّسق…"
  docker compose stop neo4j >/dev/null
  docker run --rm --volumes-from "$NEO4J" -v "$MOUNT":/backup alpine:3.20 tar czf /backup/neo4j.tgz -C / data
  docker compose start neo4j >/dev/null
fi

if [ "$WITH_QDRANT" = "1" ]; then
  echo "▶ لقطة فهرس المتجهات (Qdrant)…"
  docker compose exec -T backend python - > "$OUT/qdrant.snapshot" <<'PY'
import os, sys, urllib.request, json
base, key = os.environ["QDRANT_URL"].rstrip("/"), os.environ.get("QDRANT_API_KEY", "")
h = {"api-key": key} if key else {}
req = lambda m, p: urllib.request.urlopen(urllib.request.Request(base + p, method=m, headers=h), timeout=600)
names = [c["name"] for c in json.load(req("GET", "/collections"))["result"]["collections"]]
if not names:
    sys.exit(0)
# one collection per embedding model; the active one is the newest — full-storage snapshot covers all
snap = json.load(req("POST", "/snapshots"))["result"]["name"]
sys.stdout.buffer.write(req("GET", f"/snapshots/{snap}").read())
req("DELETE", f"/snapshots/{snap}")
PY
  [ -s "$OUT/qdrant.snapshot" ] || rm -f "$OUT/qdrant.snapshot"
fi

cp .env "$OUT/env.backup" 2>/dev/null || true

ENCRYPTED=0
if [ -n "$PASS" ]; then
  echo "▶ تشفير الملفات (AES-256 + PBKDF2)…"
  for f in "$OUT"/*; do
    [ -f "$f" ] || continue
    docker run --rm -i -e P="$PASS" alpine:3.20 sh -c 'apk add -q --no-cache openssl >/dev/null && \
      openssl enc -aes-256-cbc -salt -pbkdf2 -iter 600000 -pass env:P' < "$f" > "$f.enc"
    test -s "$f.enc"
    rm -f "$f"
  done
  ENCRYPTED=1
else
  echo "⚠️  BACKUP_PASSPHRASE غير مضبوط: النسخة غير مشفّرة وتحوي كوكيز X وأسراراً — احفظها في مكان محمي."
fi

echo "▶ كتابة manifest.json…"
{
  echo "{"
  echo "  \"created\": \"$(date -u +%Y-%m-%dT%H:%M:%SZ)\","
  echo "  \"alembic_head\": \"$HEAD\","
  echo "  \"git_commit\": \"$(git rev-parse --short HEAD 2>/dev/null || echo unknown)\","
  echo "  \"encrypted\": $ENCRYPTED,"
  echo "  \"row_counts\": \"$COUNTS\","
  echo "  \"duration_seconds\": $(( $(date +%s) - T0 )),"
  echo "  \"files\": {"
  first=1
  for f in "$OUT"/*; do
    [ -f "$f" ] && [ "$(basename "$f")" != "manifest.json" ] || continue
    sum=$(sha256sum "$f" | cut -d' ' -f1)
    size=$(wc -c < "$f" | tr -d ' ')
    [ $first = 1 ] || echo ","
    printf '    "%s": {"sha256": "%s", "bytes": %s}' "$(basename "$f")" "$sum" "$size"
    first=0
  done
  echo ""
  echo "  }"
  echo "}"
} > "$OUT/manifest.json"

chmod -R go-rwx "$OUT"

KEEP="${BACKUP_KEEP:-14}"
if [ "$KEEP" -gt 0 ] 2>/dev/null; then
  ls -1dt "$DEST"/moj-* 2>/dev/null | tail -n +$((KEEP + 1)) | while read -r old; do
    echo "▶ حذف نسخة قديمة (BACKUP_KEEP=$KEEP): $old"; rm -rf "$old"
  done
fi

echo "✅ النسخة في: $OUT  (head $HEAD، $(( $(date +%s) - T0 ))s)"
ls -lh "$OUT"
