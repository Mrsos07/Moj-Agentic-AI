#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════════════════════════
# تحديث موج في الإنتاج إلى آخر نسخة على GitHub (الفرع main) — القسم ١٠ في دليل_الدوكر.txt مؤتمتاً.
#
#   cd /opt/moj && ./scripts/update.sh            ← نسخة احتياطية ثم سحب ثم بناء ثم فحص الصحة
#   ./scripts/update.sh --check                   ← يعرض ما الجديد فقط، بلا أي تغيير
#   ./scripts/update.sh --force                   ← يعيد البناء حتى لو لم يتغير شيء
#   ./scripts/update.sh --skip-backup             ← بلا نسخة احتياطية (غير مستحسن)
#   ./scripts/update.sh --with-graph              ← النسخة تشمل neo4j وqdrant (أبطأ)
#
# الضمانات:
#   - يرفض العمل إن كانت في المجلد تعديلات محلية على ملفات المستودع (لا يمسحها أبداً).
#   - السحب fast-forward فقط (لا دمج ولا إعادة كتابة تاريخ).
#   - نسخة احتياطية قبل أي تغيير (scripts/backup.sh؛ مشفّرة إن وُجد BACKUP_PASSPHRASE أو
#     BACKUP_PASSPHRASE_FILE، أو الملف /root/.moj-backup-pass).
#   - compose يشغّل ترحيل القاعدة (migrate) قبل الخادم الخلفي؛ ثم ينتظر السكربت «healthy» لكل الخدمات.
#   - لا يستخدم أبداً  docker compose down -v .
#   - إن فشل شيء: يطبع أوامر الرجوع للنسخة السابقة (الكود + استعادة القاعدة) ولا ينفّذها وحده،
#     لأن ترحيل القاعدة قد يكون تقدّم ويحتاج قرار المالك.
#   - سجل كامل في backups/update-<التاريخ>.log
# ═══════════════════════════════════════════════════════════════════════════
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$(pwd)"

BRANCH="${MOJ_BRANCH:-main}"
REMOTE="${MOJ_REMOTE:-origin}"
HEALTH_TIMEOUT="${MOJ_HEALTH_TIMEOUT:-900}"     # ثوانٍ لانتظار healthy بعد البناء
CHECK=0; FORCE=0; SKIP_BACKUP=0; WITH_GRAPH=0
for a in "$@"; do
  case "$a" in
    --check) CHECK=1 ;;
    --force) FORCE=1 ;;
    --skip-backup) SKIP_BACKUP=1 ;;
    --with-graph) WITH_GRAPH=1 ;;
    -h|--help) sed -n '2,22p' "$0"; exit 0 ;;
    *) echo "❌ خيار غير معروف: $a (استخدم --help)"; exit 2 ;;
  esac
done

mkdir -p backups
LOG="backups/update-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee -a "$LOG") 2>&1

step() { echo; echo "── $* ($(date '+%H:%M:%S'))"; }
fail() { echo; echo "❌ $*"; rollback_help; exit 1; }
rollback_help() {
  [ -n "${OLD_COMMIT:-}" ] || return 0
  cat <<EOF

للرجوع إلى النسخة السابقة ($OLD_COMMIT):
  cd $ROOT
  git checkout --detach $OLD_COMMIT
  docker compose up -d --build
إن كان ترحيل القاعدة قد تقدّم والنسخة القديمة لا تعمل معه، استعد النسخة الاحتياطية المأخوذة قبل التحديث:
  ./scripts/restore.sh ${BACKUP_DIR:-backups/moj-<التاريخ>}
ثم عد لاحقاً إلى الفرع:  git checkout $BRANCH
السجل الكامل: $ROOT/$LOG
EOF
}

# ── المتطلبات ──
step "فحص المتطلبات"
command -v git >/dev/null || fail "git غير مثبّت"
docker compose version >/dev/null 2>&1 || fail "docker compose غير متاح (هل Docker يعمل؟ هل المستخدم في مجموعة docker؟)"
[ -f .env ] || fail ".env غير موجود في $ROOT — انظر القسم ٥ في دليل_الدوكر.txt"
[ -d .git ] || fail "$ROOT ليس مستودع git"
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  git status --short --untracked-files=no
  fail "توجد تعديلات محلية على ملفات المستودع أعلاه — احفظها أو أرجعها يدوياً (لن أمسحها)"
fi

OLD_COMMIT="$(git rev-parse --short HEAD)"
CUR_BRANCH="$(git rev-parse --abbrev-ref HEAD)"
[ "$CUR_BRANCH" = "$BRANCH" ] || fail "المجلد على الفرع «$CUR_BRANCH» لا «$BRANCH» — git checkout $BRANCH أولاً"

step "جلب آخر نسخة من GitHub ($REMOTE/$BRANCH)"
git fetch --prune "$REMOTE" "$BRANCH" || fail "تعذّر الاتصال بـ GitHub (الشبكة أو صلاحية القراءة)"
NEW_COMMIT="$(git rev-parse --short "$REMOTE/$BRANCH")"
if ! git merge-base --is-ancestor HEAD "$REMOTE/$BRANCH"; then
  fail "النسخة المحلية ($OLD_COMMIT) ليست أصلاً لـ $REMOTE/$BRANCH ($NEW_COMMIT) — لا سحب fast-forward ممكن"
fi
PENDING="$(git rev-list --count HEAD.."$REMOTE/$BRANCH")"
echo "الحالية: $OLD_COMMIT  ←  الأحدث: $NEW_COMMIT  ($PENDING إيداع جديد)"
if [ "$PENDING" -gt 0 ]; then
  git log --oneline --no-decorate HEAD.."$REMOTE/$BRANCH" | head -n 30
fi
if [ "$CHECK" = 1 ]; then
  echo; echo "ℹ️  --check: لم يتغير شيء."; exit 0
fi
if [ "$PENDING" = 0 ] && [ "$FORCE" = 0 ]; then
  echo; echo "✅ النظام على آخر نسخة ($OLD_COMMIT). لإعادة البناء رغم ذلك: --force"; exit 0
fi

# ── نسخة احتياطية قبل أي تغيير ──
BACKUP_DIR=""
if [ "$SKIP_BACKUP" = 0 ]; then
  step "نسخة احتياطية قبل التحديث"
  if [ -z "${BACKUP_PASSPHRASE:-}" ] && [ -z "${BACKUP_PASSPHRASE_FILE:-}" ] && [ -r /root/.moj-backup-pass ]; then
    export BACKUP_PASSPHRASE_FILE=/root/.moj-backup-pass
  fi
  [ -n "${BACKUP_PASSPHRASE:-}${BACKUP_PASSPHRASE_FILE:-}" ] || echo "⚠️  بلا عبارة تشفير: النسخة غير مشفّرة وفيها كوكيز X والأسرار"
  BEFORE="$(ls -1d backups/moj-* 2>/dev/null | sort | tail -n1 || true)"
  extra=()
  [ "$WITH_GRAPH" = 1 ] && extra=(--with-neo4j --with-qdrant)
  ./scripts/backup.sh backups "${extra[@]}" || fail "فشلت النسخة الاحتياطية — أوقفت التحديث قبل أي تغيير"
  BACKUP_DIR="$(ls -1d backups/moj-* 2>/dev/null | sort | tail -n1 || true)"
  [ -n "$BACKUP_DIR" ] && [ "$BACKUP_DIR" != "$BEFORE" ] || fail "لم أجد مجلد النسخة الجديدة في backups/"
  echo "✅ النسخة: $BACKUP_DIR"
else
  echo "⚠️  --skip-backup: بلا نسخة احتياطية"
fi

# ── السحب والبناء ──
step "سحب الكود (fast-forward فقط)"
git pull --ff-only "$REMOTE" "$BRANCH" || fail "تعذّر السحب"
echo "✅ الكود الآن على $(git rev-parse --short HEAD)"

step "البناء والتشغيل (الترحيل يعمل قبل الخادم الخلفي)"
docker compose up -d --build --remove-orphans || fail "فشل البناء أو التشغيل"

# ── انتظار الصحة ──
step "انتظار جاهزية الخدمات (حتى ${HEALTH_TIMEOUT} ث)"
deadline=$(( $(date +%s) + HEALTH_TIMEOUT ))
while :; do
  # خدمة لها healthcheck يجب أن تكون healthy، وبلا healthcheck يكفي running؛ migrate تنتهي بنجاح
  # فاصل صريح «|»: خدمة بلا healthcheck حقل صحتها فارغ، والفصل بالمسافات كان يزيح الأعمدة فيُقرأ رمز
  # الخروج «0» كأنه حالة صحة (قيس على الإنتاج 2026-12-16: agent-sandbox(0) وcaddy(0) وmigrate(exited))
  bad="$(docker compose ps -a --format '{{.Service}}|{{.State}}|{{.Health}}|{{.ExitCode}}' | awk -F'|' '
    $1=="migrate" { if ($2!="exited" || $4!="0") print $1"("$2")"; next }
    $2!="running" { print $1"("$2")"; next }
    $3!="" && $3!="healthy" { print $1"("$3")" }')"
  [ -z "$bad" ] && break
  if [ "$(date +%s)" -ge "$deadline" ]; then
    docker compose ps -a
    echo "آخر سجلات الخدمات غير الجاهزة:"
    for s in $(echo "$bad" | sed 's/(.*//'); do docker compose logs --tail=40 "$s" || true; done
    fail "لم تجهز الخدمات خلال ${HEALTH_TIMEOUT} ث: $bad"
  fi
  echo "… بانتظار: $bad"
  sleep 10
done
docker compose ps

step "فحوص ما بعد التحديث"
port="$(grep -E '^BACKEND_LOCAL_PORT=' .env | tail -n1 | cut -d= -f2 || true)"
curl -fsS "http://127.0.0.1:${port:-8000}/health" >/dev/null && echo "✅ /health يستجيب" \
  || fail "الخادم الخلفي لا يستجيب على /health"
docker compose exec -T backend python scripts/db_migrate.py current || echo "⚠️  تعذّر عرض رأس الترحيل"

step "تنظيف الصور القديمة"
docker image prune -f >/dev/null && echo "✅ تم"

echo
echo "✅ اكتمل التحديث: $OLD_COMMIT ← $(git rev-parse --short HEAD)"
[ -n "$BACKUP_DIR" ] && echo "   النسخة الاحتياطية قبل التحديث: $BACKUP_DIR"
echo "   السجل: $ROOT/$LOG"
echo "ملاحظة: أدوات MCP المضافة من اللوحة وقت التشغيل تعيش داخل الصورة — أعد إضافتها إن لزم (القسم ١٠)."
