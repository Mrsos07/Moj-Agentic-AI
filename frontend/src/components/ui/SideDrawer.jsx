import { useEffect, useRef } from 'react'
import { X } from 'lucide-react'

/**
 * درج جانبي موحّد (RTL: يفتح من اليمين): طبقة خلفية، عنوان، زر إغلاق، Esc يغلق، والتركيز ينتقل للدرج عند فتحه
 * ويعود لما كان عليه عند إغلاقه — لقارئ الشاشة ولوحة المفاتيح.
 * @param {{ open:boolean, onClose:()=>void, title:string, Icon?:any, children:any, width?:string }} props
 */
export default function SideDrawer({ open, onClose, title, Icon = null, children, width = 'sm:w-[460px]' }) {
  const panelRef = useRef(null)
  const returnFocusRef = useRef(null)

  useEffect(() => {
    if (!open) return undefined
    returnFocusRef.current = document.activeElement
    const t = setTimeout(() => panelRef.current?.focus(), 50)
    const esc = (e) => { if (e.key === 'Escape') onClose() }
    document.addEventListener('keydown', esc)
    return () => {
      clearTimeout(t)
      document.removeEventListener('keydown', esc)
      returnFocusRef.current?.focus?.()
    }
  }, [open, onClose])

  return (
    <>
      <div
        className={`fixed inset-0 bg-black/20 z-40 transition-opacity duration-300 ${open ? 'opacity-100' : 'opacity-0 pointer-events-none'}`}
        onClick={onClose}
        aria-hidden
      />
      <aside
        ref={panelRef}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-label={title}
        aria-hidden={!open}
        className={`moj-glass-strong fixed top-0 right-0 h-full w-full ${width} z-50 flex flex-col outline-none transition-transform duration-300 ${open ? 'translate-x-0' : 'translate-x-full'}`}
      >
        <div className="flex items-center justify-between px-5 py-4 border-b border-border-light dark:border-border-dark shrink-0">
          <div className="flex items-center gap-2">
            {Icon && <Icon className="text-primary" size={20} aria-hidden />}
            <h3 className="text-base font-bold text-text-primary-light dark:text-text-primary-dark">{title}</h3>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="moj-pill moj-hover size-8 flex items-center justify-center rounded-xl text-text-secondary-light dark:text-text-secondary-dark focus-visible:ring-2 focus-visible:ring-primary/60"
            aria-label="إغلاق"
            title="إغلاق"
          >
            <X size={18} aria-hidden />
          </button>
        </div>
        <div className="flex-1 overflow-y-auto p-4">{open ? children : null}</div>
      </aside>
    </>
  )
}
