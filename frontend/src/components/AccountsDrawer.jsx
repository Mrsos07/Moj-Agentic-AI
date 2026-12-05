import { useCallback, useEffect, useState } from 'react'
import axios from 'axios'
import {
  MdManageAccounts,
  MdClose,
  MdRefresh,
  MdPerson,
  MdPushPin,
  MdChat,
  MdTune,
  MdOpenInNew,
} from 'react-icons/md'

/**
 * درج "حساباتي" — يعرض حسابات X ببطاقات بروفايل غنية ويسمح بتثبيت حساب.
 * أي إجراء لاحق في الشات يُنفّذ على الحساب المثبّت.
 *
 * Props:
 *  - open: boolean
 *  - onClose: () => void
 *  - pinned: string | null
 *  - onPin: (label|null) => void
 */
const AccountsDrawer = ({ open, onClose, pinned, onPin }) => {
  const [accounts, setAccounts] = useState([])
  const [agentsByLabel, setAgentsByLabel] = useState({})
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  const loadAccounts = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const token = localStorage.getItem('token')
      const headers = token ? { Authorization: `Bearer ${token}` } : {}
      const [accRes, agentsRes] = await Promise.all([
        axios.get('/api/x/accounts', { headers, timeout: 8000 }),
        axios.get('/api/aeos/agents', { headers, timeout: 8000 }).catch(() => ({ data: { agents: [] } })),
      ])
      setAccounts(Array.isArray(accRes.data?.accounts) ? accRes.data.accounts : [])
      const byLabel = {}
      ;(agentsRes.data?.agents || []).forEach(a => { byLabel[a.account_username] = a })
      setAgentsByLabel(byLabel)
    } catch (e) {
      setError('تعذّر تحميل الحسابات')
      setAccounts([])
      setAgentsByLabel({})
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    if (open) loadAccounts()
  }, [open, loadAccounts])

  const togglePin = (label) => {
    onPin(label === pinned ? null : label)
  }

  const fmtWake = (iso) => {
    if (!iso) return '—'
    try {
      return new Date(iso).toLocaleString('ar-SA', { hour: '2-digit', minute: '2-digit', day: '2-digit', month: '2-digit' })
    } catch { return '—' }
  }

  const fmtDate = (iso) => {
    if (!iso) return '—'
    try { return new Date(iso).toLocaleDateString('ar-SA') } catch { return '—' }
  }

  return (
    <>
      {/* Overlay */}
      <div
        className={`fixed inset-0 bg-black/40 backdrop-blur-sm z-40 transition-opacity duration-300 ${
          open ? 'opacity-100' : 'opacity-0 pointer-events-none'
        }`}
        onClick={onClose}
      />

      {/* Drawer */}
      <aside
        className={`moj-glass-strong fixed top-0 right-0 h-full w-full sm:w-[440px] z-50 flex flex-col transition-transform duration-300 ${
          open ? 'translate-x-0' : 'translate-x-full'
        }`}
      >
        {/* Header */}
        <div className="flex items-center justify-between px-5 py-4 border-b border-border-light dark:border-border-dark shrink-0">
          <div className="flex items-center gap-2">
            <MdManageAccounts className="text-primary" size={22} />
            <h3 className="text-base font-bold text-text-primary-light dark:text-text-primary-dark">
              حساباتي
            </h3>
          </div>
          <div className="flex items-center gap-1">
            <button
              onClick={loadAccounts}
              className="moj-pill moj-hover size-8 flex items-center justify-center rounded-xl text-text-secondary-light dark:text-text-secondary-dark"
              title="تحديث"
              aria-label="تحديث"
            >
              <MdRefresh size={20} />
            </button>
            <button
              onClick={onClose}
              className="moj-pill moj-hover size-8 flex items-center justify-center rounded-xl text-text-secondary-light dark:text-text-secondary-dark"
              title="إغلاق"
              aria-label="إغلاق"
            >
              <MdClose size={20} />
            </button>
          </div>
        </div>

        {/* Hint + status */}
        <div className="px-5 py-3 border-b border-border-light dark:border-border-dark shrink-0">
          <p className="text-xs text-text-secondary-light dark:text-text-secondary-dark leading-relaxed">
            اضغط على حساب <b>لتثبيته</b> — بعدها أي إجراء تطلبه (نشر، رد، لايك،
            متابعة...) يُنفّذ تلقائياً على الحساب المثبّت دون ذكر اسمه.
          </p>
          <div className="mt-2 text-xs font-medium">
            {pinned ? (
              <span className="text-text-secondary-light dark:text-text-secondary-dark">
                المثبّت حالياً:{' '}
                <span className="text-primary font-bold" dir="ltr">@{pinned}</span>
              </span>
            ) : (
              <span className="text-text-secondary-light dark:text-text-secondary-dark">
                لا يوجد حساب مثبّت — سيُستخدم الحساب الافتراضي.
              </span>
            )}
          </div>
        </div>

        {/* List */}
        <div className="flex-1 overflow-y-auto p-4 space-y-3">
          {loading ? (
            <div className="flex items-center justify-center py-10">
              <div className="w-6 h-6 border-2 border-primary border-t-transparent rounded-full animate-spin" />
            </div>
          ) : error ? (
            <div className="text-center text-sm text-red-500 py-10">{error}</div>
          ) : accounts.length === 0 ? (
            <div className="text-center text-sm text-text-secondary-light dark:text-text-secondary-dark py-10">
              لا توجد حسابات. ارفع ملف كوكيز أولاً.
            </div>
          ) : (
            accounts.map((acc) => {
              const label = acc.label
              const isPinned = label === pinned
              const agent = agentsByLabel[label] || null
              const xp = agent?.x_profile || null
              const enabled = agent?.enabled || false
              const within = agent?.within_active_hours ?? true
              const employeeId = agent?.employee_id
              return (
                <div
                  key={label}
                  role="group"
                  className={`moj-card overflow-hidden ${isPinned ? 'ring-1 ring-primary/40' : ''}`}
                >
                  {/* غلاف X + أفاتار متداخل — منطقة التثبيت */}
                  <button
                    type="button"
                    onClick={() => togglePin(label)}
                    aria-pressed={isPinned}
                    title={isPinned ? 'إلغاء التثبيت' : 'تثبيت الحساب'}
                    className="block w-full text-start"
                  >
                    <div className="h-20 overflow-hidden bg-gradient-to-l from-primary/30 to-primary/5">
                      {xp?.banner_url && <img src={xp.banner_url} alt="" className="w-full h-full object-cover" />}
                    </div>
                    <div className="px-4">
                      <div className="-mt-7 flex items-end justify-between gap-2">
                        <span className="size-14 rounded-full border-4 border-white/90 dark:border-card-dark bg-primary/10 overflow-hidden flex items-center justify-center shrink-0">
                          {xp?.avatar_url
                            ? <img src={xp.avatar_url} alt="" className="w-full h-full object-cover" />
                            : <MdPerson className="text-primary" size={24} />}
                        </span>
                        <span
                          className={`flex items-center gap-1 text-[11px] font-bold px-2.5 py-1.5 rounded-xl shrink-0 ${
                            isPinned ? 'moj-primary text-white' : 'moj-pill text-text-primary-light dark:text-text-primary-dark'
                          }`}
                        >
                          <MdPushPin size={13} /> {isPinned ? 'مثبّت' : 'تثبيت'}
                        </span>
                      </div>
                      <div className="mt-2 min-w-0 text-start">
                        <p className="text-sm font-bold text-text-primary-light dark:text-text-primary-dark truncate">
                          {xp?.name || label}
                        </p>
                        <p className="text-[11px] text-text-secondary-light dark:text-text-secondary-dark truncate">
                          <span dir="ltr" className="inline-block">@{label}</span>
                        </p>
                      </div>
                    </div>
                  </button>

                  <div className="px-4 pb-4">
                    {xp?.bio && (
                      <p className="mt-2 text-xs text-text-primary-light dark:text-text-primary-dark leading-relaxed whitespace-pre-line line-clamp-2">
                        {xp.bio}
                      </p>
                    )}

                    {agent ? (
                      <div className="grid grid-cols-1 min-[360px]:grid-cols-3 gap-2 mt-3">
                        <div className="moj-stat">
                          <span className="block text-[11px] text-text-secondary-light dark:text-text-secondary-dark">الحالة</span>
                          <span className={`block text-[11px] font-semibold ${enabled ? (within ? 'text-green-600 dark:text-green-400' : 'text-amber-500') : 'text-text-secondary-light dark:text-text-secondary-dark'}`}>
                            {enabled ? (within ? 'نشط ويعمل' : 'خارج الساعات') : 'متوقف'}
                          </span>
                        </div>
                        <div className="moj-stat">
                          <span className="block text-[11px] text-text-secondary-light dark:text-text-secondary-dark">الدورات</span>
                          <span className="block text-sm font-semibold text-primary">{agent?.cycles_completed ?? 0}</span>
                        </div>
                        <div className="moj-stat">
                          <span className="block text-[11px] text-text-secondary-light dark:text-text-secondary-dark">الإيقاظ التالي</span>
                          <span className="block text-[11px] font-semibold text-text-primary-light dark:text-text-primary-dark">{fmtWake(agent?.next_wake_at)}</span>
                        </div>
                      </div>
                    ) : (
                      <div className="mt-3 flex items-center gap-2">
                        <span className="text-[11px] text-text-secondary-light dark:text-text-secondary-dark">لا يوجد وكيل لهذا الحساب بعد</span>
                        <button
                          type="button"
                          onClick={() => {
                            window.dispatchEvent(new CustomEvent('mwj:open_agents', { detail: { label } }))
                            onClose?.()
                          }}
                          className="moj-pill moj-hover text-[11px] font-semibold px-2.5 py-1 rounded-xl text-primary"
                        >
                          إنشاء وكيل
                        </button>
                      </div>
                    )}

                    <p className="mt-2.5 text-[10px] text-text-secondary-light dark:text-text-secondary-dark truncate">
                      ملف الكوكيز: <span dir="ltr" className="inline-block">{acc.filename || '—'}</span> · أُضيف {fmtDate(acc.created_at)}
                    </p>

                    <div className="flex items-center gap-2 mt-2.5">
                      <button
                        type="button"
                        disabled={!employeeId}
                        onClick={() => {
                          window.dispatchEvent(new CustomEvent('mwj:open_employee_chat', { detail: { label } }))
                          onClose?.()
                        }}
                        className="moj-pill moj-hover flex items-center gap-1 text-[11px] px-2.5 py-1.5 rounded-xl text-text-primary-light dark:text-text-primary-dark disabled:opacity-40"
                        title="افتح شاتاً خاصاً بهذا الوكيل"
                      >
                        <MdChat size={14} /> دردشة مع الوكيل
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          window.dispatchEvent(new CustomEvent('mwj:open_agents', { detail: { label } }))
                          onClose?.()
                        }}
                        className="moj-pill moj-hover flex items-center gap-1 text-[11px] px-2.5 py-1.5 rounded-xl text-text-primary-light dark:text-text-primary-dark"
                        title="افتح بطاقة الوكيل في درج الوكلاء"
                      >
                        <MdTune size={14} /> إعدادات الوكيل
                      </button>
                      <a
                        href={`https://x.com/${label}`}
                        target="_blank"
                        rel="noreferrer"
                        className="moj-pill moj-hover flex items-center gap-1 text-[11px] px-2.5 py-1.5 rounded-xl text-text-primary-light dark:text-text-primary-dark"
                        title={`فتح @${label} على X`}
                      >
                        <MdOpenInNew size={14} /> فتح على X
                      </a>
                    </div>
                  </div>
                </div>
              )
            })
          )}
        </div>
      </aside>
    </>
  )
}

export default AccountsDrawer
