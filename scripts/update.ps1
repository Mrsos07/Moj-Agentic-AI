# تحديث موج في الإنتاج — غلاف PowerShell لـ scripts/update.sh (الخادم Ubuntu وbash هو المنفّذ الفعلي).
# يعمل حيث يوجد pwsh وbash معاً (مثلاً pwsh مثبّت على الخادم). على Ubuntu بلا pwsh استخدم مباشرة:
#     cd /opt/moj && ./scripts/update.sh
# الخيارات تُمرَّر كما هي: --check  --force  --skip-backup  --with-graph
$ErrorActionPreference = 'Stop'
$script = Join-Path $PSScriptRoot 'update.sh'
if (-not (Get-Command bash -ErrorAction SilentlyContinue)) { throw 'bash غير موجود: شغّل scripts/update.sh على خادم لينكس' }
& bash $script @args
exit $LASTEXITCODE
