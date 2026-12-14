import { Check, X } from 'lucide-react'
import { MdCheckCircle, MdError } from 'react-icons/md'

// شريط الحفظ أسفل قائمة الوكلاء أثناء جلسة التعديل الموحّدة
const FIELD_LABELS = { name: 'الاسم', bio: 'النبذة', avatar: 'الصورة الشخصية', banner: 'الغلاف', role: 'الدور' }

const fieldRow = (label, state, reason) => (
  <div key={label} className="flex items-center gap-1.5 text-[11px]">
    {state === 'ok' && <MdCheckCircle size={13} className="text-green-600 dark:text-green-400 shrink-0" />}
    {state === 'fail' && <MdError size={13} className="text-red-500 shrink-0" />}
    {state === 'unknown' && <span className="size-3 rounded-full border border-amber-500 shrink-0" />}
    <span className="text-text-primary-light dark:text-text-primary-dark">{label}</span>
    <span className="text-text-secondary-light dark:text-text-secondary-dark">
      {state === 'ok' ? 'محفوظ' : state === 'fail' ? `فشل${reason ? ` — ${reason}` : ''}` : 'لم يتأكد'}
    </span>
  </div>
)

const UnsavedChangesBar = ({ session, dirty, invalid, fieldMarks, onSave, onDiscard, onRetry, onClose }) => {
  const st = session.status
  const failed = session.results?.x === 'failed' || session.results?.role === 'failed'

  return (
    <div className="sticky bottom-0 z-10 mt-3">
      <div className="moj-glass-strong rounded-2xl px-3 py-2.5 mx-1 mb-1 shadow-lg">
        {st === 'editing' && (
          <div className="flex items-center gap-2 flex-wrap">
            <span className="text-xs font-semibold text-text-primary-light dark:text-text-primary-dark">
              لديك تغييرات غير محفوظة
            </span>
            <span className="text-[11px] text-text-secondary-light dark:text-text-secondary-dark">({dirty.length})</span>
            <span className="flex-1" />
            <button type="button" onClick={onDiscard} className="moj-btn moj-btn-ghost moj-btn-sm">إلغاء</button>
            <button type="button" onClick={onSave} disabled={invalid} className="moj-btn moj-btn-primary">
              <Check size={14} />
              حفظ التغييرات
            </button>
          </div>
        )}
        {st === 'saving' && (
          <div className="flex items-center gap-2 text-xs font-medium text-text-primary-light dark:text-text-primary-dark">
            <span className="w-3.5 h-3.5 border-2 border-primary dark:border-white border-t-transparent rounded-full animate-spin" />
            جارٍ حفظ التغييرات…
          </div>
        )}
        {st === 'confirming' && (
          <div className="flex items-center gap-2">
            <span className="w-3.5 h-3.5 border-2 border-primary dark:border-white border-t-transparent rounded-full animate-spin" />
            <span className="text-xs font-medium text-text-primary-light dark:text-text-primary-dark">
              أُرسلت إلى X — بانتظار تأكيد الحساب…
            </span>
            <span className="flex-1" />
            <button type="button" onClick={onClose} className="moj-btn moj-btn-ghost moj-btn-sm">إغلاق</button>
          </div>
        )}
        {st === 'done' && (
          <div className="flex items-center gap-2 text-xs font-semibold text-green-700 dark:text-green-400">
            <MdCheckCircle size={15} />
            تم حفظ التغييرات بنجاح
          </div>
        )}
        {(st === 'partial' || st === 'unconfirmed') && (
          <div className="space-y-1.5">
            <p className="text-xs font-semibold text-text-primary-light dark:text-text-primary-dark">
              {st === 'partial' ? 'حُفظ بعض التغييرات وتعذّر الباقي' : 'لم يصل تأكيد من X — راجع نتيجة التطبيق في المحادثة'}
            </p>
            <div className="space-y-1">
              {dirty.map((f) => fieldRow(FIELD_LABELS[f], fieldMarks[f] || 'unknown',
                f === 'role' ? session.errors?.role : session.errors?.x))}
            </div>
            <div className="flex items-center gap-2 pt-1">
              {failed && (
                <button type="button" onClick={onRetry} className="moj-btn moj-btn-primary moj-btn-sm">
                  إعادة المحاولة
                </button>
              )}
              <button type="button" onClick={onClose} className="moj-btn moj-btn-ghost moj-btn-sm">
                <X size={14} />
                إغلاق
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  )
}

export default UnsavedChangesBar
