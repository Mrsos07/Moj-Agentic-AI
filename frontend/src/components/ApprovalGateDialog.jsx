import { useCallback, useEffect, useRef, useState } from 'react'
import axios from 'axios'
import { ShieldCheck, Check, Ban, Clock } from 'lucide-react'
import { setApprovalHandler } from '../approvalGate'

/**
 * حوار العملية المعلّقة: الطلب ينتظر هنا قرار المالك بدل أن يفشل. يعرض ما سيُنفَّذ بالضبط ومهلة الطلب (10 دقائق).
 * موافقة ← تُعتمد ببصمة الطلب نفسه ثم تكتمل العملية تلقائياً. رفض ← يُحذف الطلب من الخادم ولا يُنفَّذ شيء.
 * يتابع حالة الطلب كل 3 ثوانٍ: موافقة من شاشة «الموافقات» تكمل العملية أيضاً، والرفض/الانتهاء هناك يلغيها.
 */
const mmss = (s) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`

export default function ApprovalGateDialog() {
  const [queue, setQueue] = useState([])            // [{ id, resolve }]
  const [grant, setGrant] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [now, setNow] = useState(Date.now())
  const current = queue[0]
  const done = useRef(false)

  useEffect(() => setApprovalHandler((id) => new Promise((resolve) => {
    setQueue((q) => [...q, { id, resolve }])
  })), [])

  const finish = useCallback((decision) => {
    if (done.current) return
    done.current = true
    current?.resolve(decision)
    setQueue((q) => q.slice(1))
  }, [current])

  useEffect(() => {
    if (!current) return undefined
    done.current = false
    setGrant(null); setError(''); setBusy(false)
    const check = async () => {
      try {
        const { data } = await axios.get(`/api/agent-security/approvals/${current.id}`)
        if (data.state === 'approved') finish('approved')
        else setGrant(data)
      } catch (e) {
        if (e?.response?.status === 404) finish('expired')
      }
    }
    check()
    const poll = setInterval(check, 3000)
    const tick = setInterval(() => setNow(Date.now()), 1000)
    return () => { clearInterval(poll); clearInterval(tick) }
  }, [current, finish])

  if (!current) return null
  const remaining = grant ? Math.max(0, Math.floor(grant.expires - now / 1000)) : null

  const decide = async (approve) => {
    setBusy(true); setError('')
    try {
      if (approve) {
        await axios.post(`/api/agent-security/approvals/${current.id}/approve`, { digest: grant.digest })
        finish('approved')
      } else {
        await axios.post(`/api/agent-security/approvals/${current.id}/reject`, {})
        finish('rejected')
      }
    } catch (e) {
      const code = e?.response?.status
      if (code === 404) finish('expired')
      else { setError(code === 429 ? 'قرارات كثيرة في وقت قصير — انتظر قليلاً ثم أعد.' : 'تعذّر حفظ القرار — أعد المحاولة.'); setBusy(false) }
    }
  }

  return (
    <div className="moj-backdrop">
      <div className="moj-dialog" role="dialog" aria-modal="true" aria-labelledby="approval-gate-title">
        <h3 id="approval-gate-title" className="flex items-center gap-2 text-sm font-bold text-text-primary-light dark:text-text-primary-dark">
          <ShieldCheck size={16} className="text-primary" aria-hidden /> عملية معلّقة بانتظار موافقتك
          {remaining !== null && (
            <span className={`ms-auto inline-flex items-center gap-1 text-[11px] font-normal ${remaining < 60 ? 'text-red-600 dark:text-red-400' : 'text-text-secondary-light dark:text-text-secondary-dark'}`}
                  aria-label={`تنتهي صلاحية الطلب بعد ${mmss(remaining)}`}>
              <Clock size={12} aria-hidden /> <span dir="ltr">{mmss(remaining)}</span>
            </span>
          )}
        </h3>
        <p className="mt-2 text-xs text-text-secondary-light dark:text-text-secondary-dark">
          لن يُنفَّذ شيء قبل قرارك. عند الموافقة تكتمل العملية تلقائياً، وعند الرفض تُلغى.
        </p>
        {grant ? (
          <>
            <p className="mt-3 text-sm font-medium text-text-primary-light dark:text-text-primary-dark" dir="ltr">
              {grant.action}{grant.agent ? ` · ${grant.agent}` : ''}
            </p>
            <pre dir="ltr" className="mt-2 max-h-56 overflow-auto rounded-xl bg-black/[0.04] dark:bg-white/[0.06] p-2 text-[11px] leading-relaxed whitespace-pre-wrap break-words text-start">
              {JSON.stringify(grant.arguments, null, 2)}
            </pre>
          </>
        ) : <p className="mt-3 text-xs text-text-secondary-light dark:text-text-secondary-dark">جارٍ تحميل تفاصيل الطلب…</p>}
        <p role="status" aria-live="polite" className="mt-2 text-xs text-red-600 dark:text-red-400 min-h-[1rem]">{error}</p>
        <div className="mt-2 flex items-center gap-2 flex-wrap">
          <button type="button" onClick={() => decide(true)} disabled={busy || !grant || remaining === 0} autoFocus
                  className="moj-btn moj-btn-primary">
            <Check size={14} aria-hidden /> موافقة وتنفيذ
          </button>
          <button type="button" onClick={() => decide(false)} disabled={busy || !grant}
                  className="moj-btn moj-btn-danger">
            <Ban size={14} aria-hidden /> رفض
          </button>
          {queue.length > 1 && <span className="ms-auto text-[11px] text-text-secondary-light dark:text-text-secondary-dark">{queue.length - 1} بالانتظار بعدها</span>}
        </div>
      </div>
    </div>
  )
}
