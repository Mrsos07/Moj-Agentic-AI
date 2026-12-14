import { useEffect, useRef } from 'react'
import { ListChecks, ChevronDown } from 'lucide-react'
import GlassIcon from './ui/GlassIcon'

/**
 * زر «مهام جاهزة» + قائمة منبثقة في شريط أدوات المُنشئ.
 * props:
 *  - tasks: [{icon, label, onSelect, disabled}] — فارغة = لا يُعرض الزر
 *  - open / onToggle / onClose: الحالة مرفوعة للمُنشئ لتبادل الإغلاق مع القوائم الأخرى
 * القائمة absolute داخل حاوية المُنشئ (relative) فتفتح للأعلى مثل قائمة الوكلاء.
 */
const ReadyTasksMenu = ({ tasks, open, onToggle, onClose }) => {
  const triggerRef = useRef(null)
  const popoverRef = useRef(null)

  // إغلاق عند النقر خارج الزر والقائمة
  useEffect(() => {
    if (!open) return
    const close = (e) => {
      if (triggerRef.current?.contains(e.target) || popoverRef.current?.contains(e.target)) return
      onClose()
    }
    document.addEventListener('mousedown', close)
    return () => document.removeEventListener('mousedown', close)
  }, [open, onClose])

  // تنقّل الأسهم بين العناصر وEsc يرجع التركيز للزر — يعمل والتركيز داخل القائمة
  const handlePopoverKeyDown = (e) => {
    const items = [...(popoverRef.current?.querySelectorAll('[role="menuitem"]') || [])]
    const i = items.indexOf(document.activeElement)
    if (e.key === 'Escape') {
      e.preventDefault()
      onClose()
      triggerRef.current?.focus()
    } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault()
      const next = e.key === 'ArrowDown' ? (i + 1) % items.length : (i <= 0 ? items.length - 1 : i - 1)
      items[next]?.focus()
    }
  }

  // التركيز على أول عنصر عند الفتح
  useEffect(() => {
    if (open) popoverRef.current?.querySelector('[role="menuitem"]')?.focus()
  }, [open])

  if (!tasks?.length) return null

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        onClick={onToggle}
        aria-haspopup="menu"
        aria-expanded={open}
        title="مهام جاهزة"
        className="moj-pill moj-hover h-9 px-2.5 rounded-xl text-xs font-medium flex items-center gap-1.5 text-text-primary-light dark:text-text-primary-dark focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60"
      >
        <GlassIcon size="sm"><ListChecks size={14} /></GlassIcon>
        <span className="hidden sm:inline">مهام جاهزة</span>
        <ChevronDown size={14} className={`opacity-60 transition-transform ${open ? 'rotate-180' : ''}`} />
      </button>

      {open && (
        <div
          ref={popoverRef}
          onKeyDown={handlePopoverKeyDown}
          className="moj-glass-strong absolute bottom-full mb-2 start-0 z-30 w-[20rem] max-w-[calc(100vw-2rem)] rounded-2xl overflow-hidden"
        >
          <div className="px-3 pt-2.5 pb-1.5">
            <p className="text-sm font-semibold text-text-primary-light dark:text-text-primary-dark">مهام جاهزة</p>
            <p className="text-[11px] text-text-secondary-light dark:text-text-secondary-dark">اختر مهمة ليبدأ الوكيل بتنفيذها.</p>
          </div>
          <div role="menu" className="max-h-[min(22rem,55vh)] overflow-y-auto px-1.5 pb-1.5">
            {tasks.map((t) => (
              <button
                key={t.label}
                type="button"
                role="menuitem"
                disabled={t.disabled}
                onClick={() => { t.onSelect(); onClose() }}
                className="w-full flex items-center gap-2.5 px-3 py-2 rounded-xl text-start text-xs font-medium text-text-primary-light dark:text-text-primary-dark hover:bg-white/60 dark:hover:bg-white/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60 active:scale-[0.98] transition disabled:opacity-40 disabled:cursor-not-allowed"
              >
                <GlassIcon size="sm"><t.icon size={14} /></GlassIcon> {t.label}
              </button>
            ))}
          </div>
        </div>
      )}
    </>
  )
}

export default ReadyTasksMenu
