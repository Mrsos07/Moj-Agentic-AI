import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Upload, ImagePlus } from 'lucide-react'

// قائمة منبثقة لزر تعديل الصورة (أفاتار/غلاف): رفع غير مدعوم حالياً + توليد
const ImageEditMenu = ({ anchorRect, onClose, onGenerate }) => {
  const ref = useRef(null)
  const [pos, setPos] = useState(null)

  useLayoutEffect(() => {
    const el = ref.current
    if (!el || !anchorRect) return
    const r = el.getBoundingClientRect()
    const vw = window.innerWidth
    const vh = window.innerHeight
    let top = anchorRect.bottom + 6
    if (top + r.height > vh - 8) top = Math.max(8, anchorRect.top - 6 - r.height)
    const left = Math.max(8, Math.min(anchorRect.left, vw - r.width - 8))
    setPos({ top, left })
  }, [anchorRect])

  useEffect(() => {
    const down = (e) => { if (ref.current && !ref.current.contains(e.target)) onClose() }
    const key = (e) => { if (e.key === 'Escape') onClose() }
    document.addEventListener('mousedown', down)
    document.addEventListener('keydown', key)
    return () => {
      document.removeEventListener('mousedown', down)
      document.removeEventListener('keydown', key)
    }
  }, [onClose])

  return (
    <div ref={ref} role="menu" aria-label="تعديل الصورة"
      className="moj-popover fixed"
      style={pos ? { top: pos.top, left: pos.left } : { top: -9999, left: -9999 }}>
      <div role="menuitem" aria-disabled="true" tabIndex={-1}
        title="غير مدعوم حالياً — الخادم يقبل الصور المولّدة فقط"
        className="moj-menu-item flex-col !items-start gap-0.5">
        <span className="flex items-center gap-2.5">
          <Upload size={14} />
          رفع صورة
        </span>
        <span className="block text-[10px] text-text-secondary-light dark:text-text-secondary-dark ms-[1.375rem]">
          غير مدعوم حالياً — الخادم يقبل الصور المولّدة فقط
        </span>
      </div>
      <button type="button" role="menuitem" className="moj-menu-item"
        onClick={() => { onGenerate(); onClose() }}>
        <ImagePlus size={14} />
        توليد صورة
      </button>
    </div>
  )
}

export default ImageEditMenu
