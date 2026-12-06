import { useCallback, useEffect, useState } from 'react'
import axios from 'axios'
import { ShieldCheck, Check, Ban, Clock, RefreshCw, History } from 'lucide-react'
import SideDrawer from './ui/SideDrawer'
import authHeaders from '../authHeaders'

/**
 * شاشة الموافقات: كل فعل حساس ينتظر قرار المالك (نشر/حذف/تغيير هوية…) مع ما سيُنفَّذ **بالضبط**، والوقت المتبقي قبل
 * انتهاء صلاحية الطلب (10 دقائق — بعدها يسقط ولا يُنفَّذ)، وزرّا موافقة/رفض، وسجل القرارات من سلسلة التدقيق.
 * الموافقة ترسل بصمة الطلب نفسه: إن تغيّر ما سيُنفَّذ بين العرض والموافقة يرفضها الخادم.
 */
const ACTION_LABEL = {
  'x.post': 'نشر تغريدة', 'x.reply': 'رد', 'x.quote': 'اقتباس', 'x.like': 'إعجاب', 'x.repost': 'إعادة نشر',
  'x.follow': 'متابعة', 'x.unfollow': 'إلغاء متابعة', 'x.delete': 'حذف تغريدة', 'x.profile': 'تعديل الملف الشخصي',
}
const DECISION = {
  requested: { label: 'طُلبت', cls: 'text-text-secondary-light dark:text-text-secondary-dark' },
  approved: { label: 'وافقت', cls: 'text-green-600 dark:text-green-400' },
  rejected: { label: 'رفضت', cls: 'text-red-600 dark:text-red-400' },
  executed: { label: 'نُفّذت', cls: 'text-primary' },
}

const left = (expires, now) => Math.max(0, Math.floor(expires - now / 1000))
const mmss = (s) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`

export default function ApprovalsDrawer({ open, onClose, onCount }) {
  const [items, setItems] = useState([])
  const [history, setHistory] = useState([])
  const [state, setState] = useState('loading')       // loading | ready | error
  const [busy, setBusy] = useState(null)
  const [message, setMessage] = useState('')
  const [now, setNow] = useState(Date.now())
  const [tab, setTab] = useState('pending')

  const load = useCallback(async () => {
    try {
      const [p, h] = await Promise.all([
        axios.get('/api/agent-security/approvals/pending', { headers: authHeaders() }),
        axios.get('/api/agent-security/approvals/history?limit=50', { headers: authHeaders() }),
      ])
      setItems(p.data.items || [])
      setHistory(h.data.items || [])
      onCount?.((p.data.items || []).length)
      setState('ready')
    } catch {
      setState('error')
    }
  }, [onCount])

  useEffect(() => {
    if (!open) return undefined
    load()
    const poll = setInterval(load, 10000)
    const tick = setInterval(() => setNow(Date.now()), 1000)
    return () => { clearInterval(poll); clearInterval(tick) }
  }, [open, load])

  const decide = async (item, approve) => {
    setBusy(item.id)
    setMessage('')
    try {
      if (approve) {
        await axios.post(`/api/agent-security/approvals/${item.id}/approve`, { digest: item.digest }, { headers: authHeaders() })
        setMessage('تمت الموافقة — سيُنفَّذ الفعل في محاولته التالية.')
      } else {
        await axios.post(`/api/agent-security/approvals/${item.id}/reject`, {}, { headers: authHeaders() })
        setMessage('رُفض الطلب ولن يُنفَّذ.')
      }
    } catch (e) {
      const code = e?.response?.status
      setMessage(code === 404 ? 'انتهت صلاحية الطلب أو تغيّر — لم يُنفَّذ شيء.'
        : code === 429 ? 'قرارات كثيرة في وقت قصير — انتظر قليلاً.' : 'تعذّر حفظ القرار — أعد المحاولة.')
    } finally {
      setBusy(null)
      load()
    }
  }

  return (
    <SideDrawer open={open} onClose={onClose} title="الموافقات" Icon={ShieldCheck}>
      <div className="flex items-center gap-2 mb-3" role="tablist" aria-label="الموافقات">
        {[['pending', `بانتظار قرارك (${items.length})`], ['history', 'سجل القرارات']].map(([key, label]) => (
          <button
            key={key}
            type="button"
            role="tab"
            aria-selected={tab === key}
            onClick={() => setTab(key)}
            className={`h-8 px-3 rounded-xl text-xs font-medium focus-visible:ring-2 focus-visible:ring-primary/60 ${tab === key ? 'moj-primary text-white' : 'moj-pill moj-hover text-text-primary-light dark:text-text-primary-dark'}`}
          >
            {key === 'history' && <History size={12} className="inline me-1" aria-hidden />}{label}
          </button>
        ))}
        <button type="button" onClick={load} className="ms-auto moj-pill moj-hover size-8 inline-flex items-center justify-center rounded-xl" aria-label="تحديث" title="تحديث">
          <RefreshCw size={14} aria-hidden />
        </button>
      </div>

      <p role="status" aria-live="polite" className="text-xs mb-2 text-primary min-h-[1rem]">{message}</p>
      {state === 'loading' && <p className="text-xs text-text-secondary-light dark:text-text-secondary-dark">جارٍ التحميل…</p>}
      {state === 'error' && <p className="text-xs text-red-600 dark:text-red-400">تعذّر تحميل الموافقات — تحقق من الاتصال ثم «تحديث».</p>}

      {state === 'ready' && tab === 'pending' && (items.length === 0 ? (
        <p className="text-xs text-text-secondary-light dark:text-text-secondary-dark">لا توجد أفعال تنتظر موافقتك.</p>
      ) : (
        <ul className="flex flex-col gap-3">
          {items.map((it) => {
            const remaining = left(it.expires, now)
            return (
              <li key={it.id} className="moj-pill rounded-2xl p-3">
                <div className="flex items-center gap-2">
                  <span className="text-sm font-bold text-text-primary-light dark:text-text-primary-dark">
                    {ACTION_LABEL[it.action] || it.action}
                  </span>
                  {it.agent && <span className="text-xs text-text-secondary-light dark:text-text-secondary-dark" dir="ltr">{it.agent}</span>}
                  <span className={`ms-auto inline-flex items-center gap-1 text-[11px] ${remaining < 60 ? 'text-red-600 dark:text-red-400' : 'text-text-secondary-light dark:text-text-secondary-dark'}`}
                        aria-label={`تنتهي صلاحية الطلب بعد ${mmss(remaining)}`}>
                    <Clock size={12} aria-hidden /> <span dir="ltr">{mmss(remaining)}</span>
                  </span>
                </div>
                <pre dir="ltr" className="mt-2 max-h-40 overflow-auto rounded-xl bg-black/[0.04] dark:bg-white/[0.06] p-2 text-[11px] leading-relaxed whitespace-pre-wrap break-words text-start">
                  {JSON.stringify(it.arguments, null, 2)}
                </pre>
                <div className="mt-2 flex items-center gap-2">
                  <button type="button" disabled={busy === it.id || remaining === 0} onClick={() => decide(it, true)}
                          className="moj-primary inline-flex items-center gap-1 h-8 px-3 rounded-xl text-xs font-medium text-white disabled:opacity-40 focus-visible:ring-2 focus-visible:ring-primary/60">
                    <Check size={14} aria-hidden /> موافقة
                  </button>
                  <button type="button" disabled={busy === it.id || remaining === 0} onClick={() => decide(it, false)}
                          className="moj-pill moj-hover inline-flex items-center gap-1 h-8 px-3 rounded-xl text-xs font-medium text-red-600 dark:text-red-400 disabled:opacity-40 focus-visible:ring-2 focus-visible:ring-primary/60">
                    <Ban size={14} aria-hidden /> رفض
                  </button>
                  {remaining === 0 && <span className="text-[11px] text-red-600 dark:text-red-400">انتهت الصلاحية</span>}
                </div>
              </li>
            )
          })}
        </ul>
      ))}

      {state === 'ready' && tab === 'history' && (history.length === 0 ? (
        <p className="text-xs text-text-secondary-light dark:text-text-secondary-dark">لا قرارات بعد.</p>
      ) : (
        <ol className="flex flex-col gap-1.5">
          {history.map((h, i) => (
            <li key={`${h.approval_id}-${h.decision}-${i}`} className="flex items-center gap-2 text-xs">
              <span className={`font-bold ${DECISION[h.decision]?.cls || ''}`}>{DECISION[h.decision]?.label || h.decision}</span>
              <span className="text-text-primary-light dark:text-text-primary-dark">{ACTION_LABEL[h.action] || h.action}</span>
              <span dir="ltr" className="ms-auto text-[11px] text-text-secondary-light dark:text-text-secondary-dark">
                {new Date(h.at * 1000).toLocaleString('ar-SA', { dateStyle: 'short', timeStyle: 'short' })}
              </span>
            </li>
          ))}
        </ol>
      ))}
    </SideDrawer>
  )
}
