// بوابة الأمان تطلب موافقة المالك على الأفعال الحساسة (403 + معرّف موافقة). كانت كل عملية «تتعذّر» فوراً ويُطلب من
// المالك إعادتها بنفسه بعد الموافقة. الآن تبقى العملية معلّقة: يظهر حوار الموافقة، وعند الموافقة يُعاد الطلب نفسه
// (نفس البصمة فتُستهلك الموافقة لمرة واحدة) فتكتمل، وعند الرفض يُحذف الطلب من الخادم وتُلغى العملية بلا تنفيذ.
import axios from 'axios'

let handler = null
export const setApprovalHandler = (fn) => { handler = fn; return () => { if (handler === fn) handler = null } }

const approvalId = (error) => {
  if (error?.response?.status !== 403) return null
  const data = error.response.data || {}
  if (/^[a-f0-9]{32}$/.test(data.approval_id || '')) return data.approval_id
  const detail = typeof data.detail === 'string' ? data.detail : ''
  return detail.includes('موافقة') ? (detail.match(/\b[a-f0-9]{32}\b/) || [])[0] || null : null
}

axios.interceptors.response.use((res) => res, async (error) => {
  const config = error?.config
  const id = approvalId(error)
  if (!id || !config || !handler || (config.url || '').includes('/api/agent-security/')) throw error
  const seen = config._approvals || []
  if (seen.includes(id)) throw error            // موافقة لم تُستهلك عند الإعادة: لا حلقة
  const decision = await handler(id)
  if (decision !== 'approved') {
    error.approvalRejected = true
    error.response.data = { ...error.response.data, detail: decision === 'expired'
      ? 'انتهت صلاحية طلب الموافقة — لم يُنفَّذ شيء' : 'رُفضت العملية — لم يُنفَّذ شيء' }
    throw error
  }
  return axios.request({ ...config, _approvals: [...seen, id] })
})
