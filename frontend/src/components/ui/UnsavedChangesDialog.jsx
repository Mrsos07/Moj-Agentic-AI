import { MdSave } from 'react-icons/md'

// حوار مغادرة مع تغييرات غير محفوظة: حفظ / تجاهل / متابعة التعديل
const UnsavedChangesDialog = ({ onSave, onDiscard, onCancel, saving }) => (
  <div className="moj-backdrop" onMouseDown={(e) => { if (e.target === e.currentTarget) onCancel() }}>
    <div className="moj-dialog" role="dialog" aria-modal="true" aria-labelledby="unsaved-title"
      onKeyDown={(e) => { if (e.key === 'Escape') { e.stopPropagation(); onCancel() } }}>
      <h3 id="unsaved-title" className="text-sm font-bold text-text-primary-light dark:text-text-primary-dark">
        لديك تغييرات غير محفوظة
      </h3>
      <p className="mt-2 text-xs text-text-secondary-light dark:text-text-secondary-dark">
        التعديلات على البطاقة لم تُحفظ بعد. ماذا تريد أن تفعل بها؟
      </p>
      <div className="mt-4 flex items-center gap-2 flex-wrap">
        <button type="button" onClick={onSave} disabled={saving}
          className="moj-btn moj-btn-primary">
          {saving
            ? <span className="w-3.5 h-3.5 border-2 border-white border-t-transparent rounded-full animate-spin" />
            : <MdSave size={14} />}
          حفظ التغييرات
        </button>
        <button type="button" onClick={onDiscard} disabled={saving}
          className="moj-btn moj-btn-danger">
          تجاهل التغييرات
        </button>
        <button type="button" onClick={onCancel} disabled={saving} autoFocus
          className="moj-btn moj-btn-ghost">
          متابعة التعديل
        </button>
      </div>
    </div>
  </div>
)

export default UnsavedChangesDialog
