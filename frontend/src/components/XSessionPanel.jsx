import { useCallback, useEffect, useRef, useState } from 'react'
import axios from 'axios'
import authHeaders from '../authHeaders'

/**
 * جلسة X للموظف (كوكيز حسابه): الحالة، اختبار الآن، وإعادة رفع الكوكيز لنفس الحساب.
 * الاختبار قراءة فقط. إعادة الرفع تمرّ بموافقة المالك (حوار الموافقة العام) ثم تُختبر تلقائياً.
 */
const STATUS = {
  ok: { label: 'صالحة', cls: 'text-emerald-700 dark:text-emerald-300' },
  expired: { label: 'منتهية', cls: 'text-red-700 dark:text-red-300' },
  invalid: { label: 'ملف غير صالح', cls: 'text-red-700 dark:text-red-300' },
  missing: { label: 'لا ملف كوكيز', cls: 'text-red-700 dark:text-red-300' },
  locked: { label: 'الحساب مقفل', cls: 'text-red-700 dark:text-red-300' },
  suspended: { label: 'الحساب معلّق', cls: 'text-red-700 dark:text-red-300' },
  unknown: { label: 'تعذّر الفحص', cls: 'text-amber-700 dark:text-amber-300' },
}
const KIND = {
  session: 'الجلسة', approval: 'موافقة معلّقة', captcha: 'كابتشا', proxy: 'البروكسي',
  timeout: 'مهلة المتصفح', unconfirmed: 'فعل لم يتأكد', locked: 'قفل/تعليق', other: 'أخرى',
}

const XSessionPanel = ({ employeeId, label, summary, onUpdated, compact = false }) => {
  const [report, setReport] = useState(null)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const fileRef = useRef(null)

  const load = useCallback(async () => {
    try {
      const res = await axios.get(`/api/aeos/employees/${employeeId}/session`, { headers: authHeaders() })
      if (res.data?.status) setReport(res.data.status)
    } catch { /* الحالة اختيارية */ }
  }, [employeeId])

  useEffect(() => { load() }, [load])

  const done = (r) => {
    setReport(r)
    setError('')
    onUpdated?.({ status: r.status, checked_at: r.checked_at, advice: r.advice, days_left: r.cookies?.days_left })
  }

  const test = async () => {
    setBusy('test')
    try {
      const res = await axios.post(`/api/aeos/employees/${employeeId}/session/test`, {},
        { headers: authHeaders(), timeout: 120000 })
      done(res.data.report)
    } catch (e) { setError(e?.response?.data?.detail || 'تعذّر الاختبار') }
    setBusy('')
  }

  const upload = async (file) => {
    if (!file) return
    setBusy('upload')
    const form = new FormData()
    form.append('cookie_file', file)
    try {
      const res = await axios.post(`/api/aeos/employees/${employeeId}/session`, form,
        { headers: authHeaders(), timeout: 180000 })
      done(res.data.report)
    } catch (e) { setError(e?.response?.data?.detail || 'تعذّر رفع الكوكيز') }
    if (fileRef.current) fileRef.current.value = ''
    setBusy('')
  }

  const cur = report || summary
  const st = STATUS[cur?.status] || null
  const inter = report?.interactions
  return (
    <div className="space-y-2 text-xs" aria-busy={!!busy}>
      <div className="flex flex-wrap items-center gap-2">
        <span>الحالة:</span>
        <strong className={st?.cls || ''}>{st?.label || 'لم تُختبر بعد'}</strong>
        {cur?.days_left != null && <span className="text-text-secondary-light dark:text-text-secondary-dark">
          (تنتهي الكوكيز بعد {cur.days_left} يوماً)</span>}
        {cur?.checked_at && <span className="text-[10px] text-text-secondary-light dark:text-text-secondary-dark">
          آخر فحص: {new Date(cur.checked_at).toLocaleString('ar')}</span>}
      </div>
      {cur?.advice && <p className="text-[11px] leading-relaxed">{cur.advice}</p>}
      {report?.live?.state && (
        <p className="text-[11px]">الفحص الحيّ: {report.live.state}{report.live.handle ? ` (@${report.live.handle})` : ''}
          {report.live.error ? ` — ${report.live.error}` : ''}</p>
      )}
      {inter && (inter.succeeded || inter.failed) ? (
        <div className="text-[11px]">
          آخر {inter.hours} ساعة: {inter.succeeded} فعل نجح، {inter.failed} فشل
          {Object.entries(inter.by_kind || {}).length > 0 && (
            <ul className="list-disc ps-5">
              {Object.entries(inter.by_kind).sort((a, b) => b[1] - a[1]).map(([k, n]) => (
                <li key={k}>{KIND[k] || k}: {n}</li>
              ))}
            </ul>
          )}
        </div>
      ) : null}
      <div className={compact ? 'flex gap-2' : 'flex flex-wrap gap-1.5'}>
        <label className={`${compact ? 'moj-btn moj-btn-secondary flex-1' : 'moj-chip'} cursor-pointer ${busy ? 'opacity-50 pointer-events-none' : ''}`}
          title="ارفع ملف كوكيز جديد (JSON) لنفس الحساب: يُستبدل بعد موافقتك ثم يُختبر تلقائياً">
          {busy === 'upload' ? 'جارِ الرفع والاختبار…' : 'تحديث الكوكيز (إعادة رفع)'}
          <input ref={fileRef} type="file" accept=".json,application/json" className="sr-only"
            aria-label={`ملف كوكيز جديد لحساب @${label}`} onChange={(e) => upload(e.target.files?.[0])} />
        </label>
        <button type="button" className={compact ? 'moj-btn moj-btn-secondary flex-1' : 'moj-chip'} onClick={test}
          disabled={!!busy} title="يفحص الملف ودخولاً حيّاً بالمتصفح وأخطاء التفاعل الأخيرة (قراءة فقط)">
          {busy === 'test' ? 'جارِ الاختبار…' : 'اختبار الجلسة'}
        </button>
      </div>
      {!compact && (
        <p className="text-[10px] text-text-secondary-light dark:text-text-secondary-dark leading-relaxed">
          يُستبدل ملف حساب @{label} وحده بعد موافقتك. الموظف يفحص جلسته تلقائياً عند أخطاء الدخول، ويوقف أفعاله على X
          حتى تُصلح، ويعيد الفحص كل 6 ساعات وفور رفع ملف جديد.
        </p>
      )}
      {error && <p className="text-[11px] text-red-700 dark:text-red-300" role="alert">{error}</p>}
    </div>
  )
}

export default XSessionPanel
