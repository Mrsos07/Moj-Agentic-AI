import { useCallback, useEffect, useState } from 'react'
import axios from 'axios'
import { Gauge, RefreshCw } from 'lucide-react'
import SideDrawer from './ui/SideDrawer'
import authHeaders from '../authHeaders'

/**
 * الاستخدام والتكلفة: إنفاق نماذج اللغة (تقديري وفعلي) آخر 24 ساعة، الميزانية اليومية إن ضُبطت ونسبة ما استُهلك منها،
 * وحدود التزامن المسموح بها (نداءات النموذج في الدقيقة، أقصى رموز المخرجات، المهلة). المشرف يرى التوزيع حسب النموذج
 * والموظف أيضاً. المصدر: GET /api/aeos/llm-usage (سجل التكلفة في PostgreSQL).
 */
const usd = (v) => (v == null ? '—' : `$${Number(v).toFixed(v < 0.01 ? 5 : 3)}`)
const num = (v) => (v == null ? '—' : Number(v).toLocaleString('ar-SA'))

function Stat({ label, value, hint }) {
  return (
    <div className="moj-pill rounded-2xl p-3">
      <div className="text-[11px] text-text-secondary-light dark:text-text-secondary-dark">{label}</div>
      <div className="text-base font-bold text-text-primary-light dark:text-text-primary-dark" dir="ltr">{value}</div>
      {hint && <div className="text-[11px] text-text-secondary-light dark:text-text-secondary-dark">{hint}</div>}
    </div>
  )
}

function Bar({ used, cap, label }) {
  if (!cap) return null
  const pct = Math.min(100, Math.round((used / cap) * 100))
  return (
    <div className="mt-2">
      <div className="flex justify-between text-[11px] text-text-secondary-light dark:text-text-secondary-dark">
        <span>{label}</span><span dir="ltr">{pct}%</span>
      </div>
      <div className="mt-1 h-2 rounded-full bg-black/[0.06] dark:bg-white/[0.08] overflow-hidden" role="progressbar"
           aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100} aria-label={label}>
        <div className={`h-full rounded-full ${pct >= 90 ? 'bg-red-500' : pct >= 70 ? 'bg-amber-500' : 'bg-primary'}`} style={{ width: `${pct}%` }} />
      </div>
    </div>
  )
}

export default function UsageDrawer({ open, onClose }) {
  const [data, setData] = useState(null)
  const [state, setState] = useState('loading')

  const load = useCallback(async () => {
    try {
      const r = await axios.get('/api/aeos/llm-usage?hours=24', { headers: authHeaders() })
      setData(r.data)
      setState('ready')
    } catch {
      setState('error')
    }
  }, [])

  useEffect(() => { if (open) load() }, [open, load])

  const mine = data?.mine || null
  const total = mine || Object.values(data?.by_tenant || {}).reduce((a, g) => ({
    calls: (a.calls || 0) + g.calls, tokens: (a.tokens || 0) + g.tokens,
    estimated_usd: (a.estimated_usd || 0) + g.estimated_usd, actual_usd: (a.actual_usd || 0) + g.actual_usd,
    error_rate: g.error_rate,
  }), {})
  const budgets = data?.budgets || {}
  const limits = data?.limits || {}

  return (
    <SideDrawer open={open} onClose={onClose} title="الاستخدام والتكلفة" Icon={Gauge}>
      <div className="flex items-center mb-3">
        <span className="text-xs text-text-secondary-light dark:text-text-secondary-dark">آخر 24 ساعة</span>
        <button type="button" onClick={load} className="ms-auto moj-pill moj-hover size-8 inline-flex items-center justify-center rounded-xl" aria-label="تحديث" title="تحديث">
          <RefreshCw size={14} aria-hidden />
        </button>
      </div>
      {state === 'loading' && <p className="text-xs text-text-secondary-light dark:text-text-secondary-dark">جارٍ التحميل…</p>}
      {state === 'error' && <p className="text-xs text-red-600 dark:text-red-400">تعذّر تحميل بيانات الاستخدام.</p>}
      {state === 'ready' && (
        <div className="flex flex-col gap-4" aria-live="polite">
          <div className="grid grid-cols-2 gap-2">
            <Stat label="نداءات النموذج" value={num(total.calls || 0)} />
            <Stat label="الرموز" value={num(total.tokens || 0)} />
            <Stat label="التكلفة الفعلية" value={usd(total.actual_usd || 0)} hint="من فاتورة المزوّد" />
            <Stat label="التكلفة التقديرية" value={usd(total.estimated_usd || 0)} hint="حسب سعر النموذج" />
          </div>

          <section aria-label="الميزانية اليومية">
            <h4 className="text-sm font-bold text-text-primary-light dark:text-text-primary-dark">الميزانية اليومية</h4>
            {Object.keys(budgets).length === 0 ? (
              <p className="text-xs text-text-secondary-light dark:text-text-secondary-dark">لا سقف يومي مضبوط — يضبطه المشرف (LLM_BUDGET_*).</p>
            ) : Object.entries(budgets).map(([scope, b]) => (
              <div key={scope} className="moj-pill rounded-2xl p-3 mt-2">
                <div className="text-xs font-medium text-text-primary-light dark:text-text-primary-dark">
                  {{ global: 'النظام كله', tenant: 'حسابك', agent: 'لكل موظف' }[scope] || scope}
                  {b.daily_usd ? <span dir="ltr"> · {usd(b.daily_usd)}/يوم</span> : null}
                  {b.daily_tokens ? <span dir="ltr"> · {num(b.daily_tokens)} رمز/يوم</span> : null}
                </div>
                {b.spent_usd != null && <Bar used={b.spent_usd} cap={b.daily_usd} label="المُستهلك من سقف الدولار" />}
                {b.spent_tokens != null && <Bar used={b.spent_tokens} cap={b.daily_tokens} label="المُستهلك من سقف الرموز" />}
              </div>
            ))}
          </section>

          <section aria-label="حدود التزامن">
            <h4 className="text-sm font-bold text-text-primary-light dark:text-text-primary-dark">الحدود المسموح بها</h4>
            <ul className="mt-1 text-xs flex flex-col gap-1 text-text-primary-light dark:text-text-primary-dark">
              <li>نداءات النموذج في الدقيقة: <b dir="ltr">{limits.rpm || 'بلا حد'}</b>{limits.tenant_rpm ? <> · لكل مستخدم <b dir="ltr">{limits.tenant_rpm}</b></> : null}</li>
              <li>الرموز في الدقيقة: <b dir="ltr">{limits.tpm || 'بلا حد'}</b></li>
              <li>أقصى رموز للرد الواحد: <b dir="ltr">{num(limits.max_output_tokens)}</b></li>
              <li>مهلة النداء: <b dir="ltr">{limits.timeout_s}s</b></li>
            </ul>
          </section>

          {data?.by_model && (
            <section aria-label="حسب النموذج">
              <h4 className="text-sm font-bold text-text-primary-light dark:text-text-primary-dark">حسب النموذج</h4>
              <table className="mt-1 w-full text-xs">
                <thead><tr className="text-text-secondary-light dark:text-text-secondary-dark">
                  <th className="text-start font-medium py-1">النموذج</th><th className="text-start font-medium">نداءات</th>
                  <th className="text-start font-medium">تكلفة</th><th className="text-start font-medium">p95</th><th className="text-start font-medium">أخطاء</th>
                </tr></thead>
                <tbody>
                  {Object.entries(data.by_model).map(([m, g]) => (
                    <tr key={m} className="border-t border-border-light dark:border-border-dark">
                      <td className="py-1" dir="ltr">{m.split('/').slice(1).join('/') || m}</td>
                      <td dir="ltr">{num(g.calls)}</td>
                      <td dir="ltr">{usd(g.actual_usd || g.estimated_usd)}</td>
                      <td dir="ltr">{g.latency_ms_p95 != null ? `${(g.latency_ms_p95 / 1000).toFixed(1)}s` : '—'}</td>
                      <td dir="ltr">{Math.round((g.error_rate || 0) * 100)}%</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </section>
          )}
        </div>
      )}
    </SideDrawer>
  )
}
