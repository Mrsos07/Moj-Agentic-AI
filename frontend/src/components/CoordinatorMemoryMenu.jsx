import { useEffect, useRef } from 'react'
import { Brain, ChevronDown } from 'lucide-react'
import GlassIcon from './ui/GlassIcon'
import MemoryPanel from './MemoryPanel'

/**
 * زر «ذاكرة المنسّق» + قائمة منسدلة في شريط أدوات المُنشئ، بجانب «مهام جاهزة» وبنفس شكلها.
 * props:
 *  - userId: المستخدم الموثَّق (ذاكرة المنسّق تُحدَّد في الخادم) — بدونه لا يُعرض الزر (دردشة وكيل)
 *  - open / onToggle / onClose: الحالة مرفوعة للمُنشئ لتبادل الإغلاق مع القوائم الأخرى
 */
const CoordinatorMemoryMenu = ({ userId, open, onToggle, onClose }) => {
  const triggerRef = useRef(null)
  const popoverRef = useRef(null)

  useEffect(() => {
    if (!open) return
    const close = (e) => {
      if (triggerRef.current?.contains(e.target) || popoverRef.current?.contains(e.target)) return
      onClose()
    }
    const esc = (e) => { if (e.key === 'Escape') { onClose(); triggerRef.current?.focus() } }
    document.addEventListener('mousedown', close)
    document.addEventListener('keydown', esc)
    return () => {
      document.removeEventListener('mousedown', close)
      document.removeEventListener('keydown', esc)
    }
  }, [open, onClose])

  if (!userId) return null

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        onClick={onToggle}
        aria-haspopup="dialog"
        aria-expanded={open}
        title="ما يتذكّره المنسّق عنك وعن فريقك"
        className="moj-pill moj-hover h-9 px-2.5 rounded-xl text-xs font-medium flex items-center gap-1.5 text-text-primary-light dark:text-text-primary-dark focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60"
      >
        <GlassIcon size="sm"><Brain size={14} /></GlassIcon>
        <span className="hidden sm:inline">ذاكرة المنسّق</span>
        <ChevronDown size={14} className={`opacity-60 transition-transform ${open ? 'rotate-180' : ''}`} />
      </button>

      {open && (
        <div
          ref={popoverRef}
          role="dialog"
          aria-label="ذاكرة المنسّق"
          className="moj-glass-strong absolute bottom-full mb-2 start-0 z-30 w-[24rem] max-w-[calc(100vw-2rem)] rounded-2xl overflow-hidden"
        >
          <div className="px-3 pt-2.5 pb-1.5">
            <p className="text-sm font-semibold text-text-primary-light dark:text-text-primary-dark">ذاكرة المنسّق</p>
            <p className="text-[11px] text-text-secondary-light dark:text-text-secondary-dark">ما يتذكّره عنك وعن فريقك — أضف تعليمة دائمة أو احذف ما لا تريده.</p>
          </div>
          <div className="max-h-[min(22rem,55vh)] overflow-y-auto px-3 pb-2.5">
            <MemoryPanel userId={userId} compact />
          </div>
        </div>
      )}
    </>
  )
}

export default CoordinatorMemoryMenu
