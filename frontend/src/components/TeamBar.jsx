import { useState } from 'react'
import { Brain } from 'lucide-react'
import GlassIcon from './ui/GlassIcon'
import MemoryPanel from './MemoryPanel'

/**
 * شريط المنسّق العام فوق صندوق الدردشة: «ذاكرة المنسّق» فقط.
 * شرائح الوكلاء أُزيلت من هنا (طلب المالك 2026-12-21): اختيار وكيل بـ@ أو من قائمة «الوكلاء» في
 * صندوق الكتابة، وإدارتهم من «إدارة الوكلاء» في الشريط الجانبي.
 * props:
 *  - userId: المستخدم الموثَّق (ذاكرة المنسّق تُحدَّد في الخادم)
 */
const TeamBar = ({ userId }) => {
  const [memoryOpen, setMemoryOpen] = useState(false)
  const pillCls =
    'moj-pill moj-hover shrink-0 inline-flex items-center gap-2 h-8 ps-2 pe-3 rounded-xl ' +
    'text-xs font-medium text-text-primary-light ' +
    'dark:text-text-primary-dark focus-visible:ring-2 ' +
    'focus-visible:ring-primary/60 disabled:opacity-40'

  return (
    <div className="moj-chat-row pt-2">
      <div className="moj-chat-col">
        <div className="flex items-center gap-2 overflow-x-auto pb-1.5">
          <button
            type="button"
            onClick={() => setMemoryOpen(o => !o)}
            className={`${pillCls} ${memoryOpen ? 'bg-primary/10 border-primary/40 text-primary' : ''}`}
            title="ما يتذكّره المنسّق عنك وعن فريقك"
          >
            <GlassIcon size="sm"><Brain size={14} /></GlassIcon> ذاكرة المنسّق
          </button>
        </div>
        {memoryOpen && (
          <div className="mt-1 mb-1 rounded-xl border border-border-light dark:border-border-dark bg-card-light dark:bg-card-dark p-2.5 max-h-72 overflow-y-auto">
            <MemoryPanel userId={userId} compact />
          </div>
        )}
      </div>
    </div>
  )
}

export default TeamBar
