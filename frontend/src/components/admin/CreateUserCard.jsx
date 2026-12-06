import { useState } from 'react'
import axios from 'axios'
import { UserPlus, KeyRound } from 'lucide-react'

const ROLE_OPTIONS = [
  { value: 'user', label: 'مستخدم' },
  { value: 'admin', label: 'مسؤول' },
  { value: 'developer', label: 'مطوّر' },
]
const input = 'h-10 px-3 rounded-lg border border-border-light dark:border-border-dark bg-white dark:bg-gray-800 text-sm text-text-primary-light dark:text-text-primary-dark focus:outline-none focus:ring-2 focus:ring-primary/60'
const pwOk = (p) => p.length >= 10 && /[A-Za-z\u0600-\u06FF]/.test(p) && /\d/.test(p)

/**
 * إنشاء حساب بدور (مستخدم/مسؤول/مطوّر — صلاحيات كل دور في تبويب «الصلاحيات»)، وتعيين كلمة مرور جديدة لمستخدم
 * (تُنهي جلساته). كلمة المرور: 10 أحرف على الأقل وتحتوي حرفاً ورقماً — نفس شرط الخادم.
 */
// بوابة الأمان تطلب موافقة المالك على الأفعال الإدارية الحساسة (رفض افتراضي): نعرض ما سيُنفَّذ بالضبط ونوافق ببصمة
// الطلب نفسه بعد تأكيد صريح، ثم نعيد المحاولة — لا تجاوز للبوابة.
async function withApproval(call, headers, notify) {
  try {
    return await call()
  } catch (err) {
    const detail = err?.response?.data?.detail || ''
    const id = (detail.match(/[a-f0-9]{32}/) || [])[0]
    if (!id) throw err
    const { data } = await axios.get(`/api/agent-security/approvals/${id}`, { headers })
    const what = JSON.stringify(data.arguments ?? data, null, 2)
    if (!window.confirm(`هذا الفعل يحتاج موافقتك:
${data.action}
${what}

موافقة وتنفيذ؟`)) {
      notify?.('أُلغي الفعل — لم يُنفَّذ شيء', 'error')
      return null
    }
    await axios.post(`/api/agent-security/approvals/${id}/approve`, { digest: data.digest }, { headers })
    return await call()
  }
}

export default function CreateUserCard({ users = [], headers, onDone, notify }) {
  const [form, setForm] = useState({ email: '', name: '', password: '', role: 'user' })
  const [reset, setReset] = useState({ userId: '', password: '' })
  const [busy, setBusy] = useState(false)
  const set = (k) => (e) => setForm((f) => ({ ...f, [k]: e.target.value }))

  const create = async (e) => {
    e.preventDefault()
    if (!pwOk(form.password)) return notify?.('كلمة المرور: 10 أحرف على الأقل وتحتوي حرفاً ورقماً', 'error')
    setBusy(true)
    try {
      const r = await withApproval(() => axios.post('/api/admin/users', form, { headers }), headers, notify)
      if (!r) return
      notify?.(`تم إنشاء الحساب ${form.email}`, 'success')
      setForm({ email: '', name: '', password: '', role: 'user' })
      onDone?.()
    } catch (err) {
      notify?.(err?.response?.data?.detail || 'تعذّر إنشاء الحساب', 'error')
    } finally {
      setBusy(false)
    }
  }

  const resetPassword = async (e) => {
    e.preventDefault()
    if (!reset.userId) return
    if (!pwOk(reset.password)) return notify?.('كلمة المرور: 10 أحرف على الأقل وتحتوي حرفاً ورقماً', 'error')
    setBusy(true)
    try {
      const r = await withApproval(() => axios.post(`/api/admin/users/${reset.userId}/password`,
        { password: reset.password }, { headers }), headers, notify)
      if (!r) return
      notify?.('تم تعيين كلمة المرور وإنهاء جلسات المستخدم', 'success')
      setReset({ userId: '', password: '' })
    } catch (err) {
      notify?.(err?.response?.data?.detail || 'تعذّر تعيين كلمة المرور', 'error')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="bg-card-light dark:bg-card-dark rounded-xl shadow-sm p-6 grid gap-6 lg:grid-cols-2">
      <form onSubmit={create} className="flex flex-col gap-3" aria-label="إنشاء مستخدم">
        <h3 className="flex items-center gap-2 text-lg font-semibold text-text-primary-light dark:text-text-primary-dark">
          <UserPlus size={18} className="text-primary" aria-hidden /> إنشاء مستخدم
        </h3>
        <input className={input} type="email" required dir="ltr" placeholder="البريد الإلكتروني" aria-label="البريد الإلكتروني"
               value={form.email} onChange={set('email')} autoComplete="off" />
        <input className={input} type="text" placeholder="الاسم (اختياري)" aria-label="الاسم" value={form.name} onChange={set('name')} />
        <input className={input} type="password" required dir="ltr" placeholder="كلمة المرور (10+ أحرف، حرف ورقم)"
               aria-label="كلمة المرور" value={form.password} onChange={set('password')} autoComplete="new-password" />
        <label className="flex items-center gap-2 text-sm text-text-primary-light dark:text-text-primary-dark">
          الدور والصلاحيات
          <select className={`${input} flex-1`} value={form.role} onChange={set('role')} aria-label="الدور">
            {ROLE_OPTIONS.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
          </select>
        </label>
        <button type="submit" disabled={busy}
                className="h-10 rounded-lg bg-primary text-white text-sm font-medium disabled:opacity-50 focus-visible:ring-2 focus-visible:ring-primary/60">
          إنشاء الحساب
        </button>
      </form>

      <form onSubmit={resetPassword} className="flex flex-col gap-3" aria-label="تعيين كلمة مرور">
        <h3 className="flex items-center gap-2 text-lg font-semibold text-text-primary-light dark:text-text-primary-dark">
          <KeyRound size={18} className="text-primary" aria-hidden /> تعيين كلمة مرور لمستخدم
        </h3>
        <select className={input} value={reset.userId} onChange={(e) => setReset((r) => ({ ...r, userId: e.target.value }))} aria-label="المستخدم">
          <option value="">اختر مستخدماً…</option>
          {users.map((u) => <option key={u.id} value={u.id}>{u.email}</option>)}
        </select>
        <input className={input} type="password" dir="ltr" placeholder="كلمة المرور الجديدة" aria-label="كلمة المرور الجديدة"
               value={reset.password} onChange={(e) => setReset((r) => ({ ...r, password: e.target.value }))} autoComplete="new-password" />
        <p className="text-xs text-text-secondary-light dark:text-text-secondary-dark">تُنهى كل جلسات المستخدم الحالية فور التعيين.</p>
        <button type="submit" disabled={busy || !reset.userId}
                className="h-10 rounded-lg border border-border-light dark:border-border-dark text-sm font-medium text-text-primary-light dark:text-text-primary-dark disabled:opacity-50">
          تعيين كلمة المرور
        </button>
      </form>
    </div>
  )
}
