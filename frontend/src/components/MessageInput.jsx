import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { Send, Paperclip, Image, FileText, UserPlus, Slash, Users } from 'lucide-react'
import GlassIcon from './ui/GlassIcon'
import ChatModelPicker from './ChatModelPicker'
import ReadyTasksMenu from './ReadyTasksMenu'
import CoordinatorMemoryMenu from './CoordinatorMemoryMenu'

const MessageInput = ({ inputValue, setInputValue, handleSendMessage, isConnected, onAttachImage, onAttachFile, onAttachCookies, onFocusRef, mentionOptions = [], readyTasks = [], memoryUserId = null }) => {
  const [isAttachOpen, setIsAttachOpen] = useState(false)
  const [agentMenuOpen, setAgentMenuOpen] = useState(false) // قائمة الوكلاء المفتوحة من الزر
  const [readyOpen, setReadyOpen] = useState(false) // قائمة «مهام جاهزة»
  const [memoryOpen, setMemoryOpen] = useState(false) // قائمة «ذاكرة المنسّق»
  const [activeIdx, setActiveIdx] = useState(0)
  const imageInputRef = useRef(null)
  const fileInputRef = useRef(null)
  const cookiesInputRef = useRef(null)
  const textareaRef = useRef(null)
  const composerRef = useRef(null)

  useEffect(() => {
    if (!onFocusRef) return
    onFocusRef.current = () => {
      textareaRef.current?.focus()
    }
  }, [onFocusRef])

  // اقتراح الوكلاء عند كتابة @ في آخر النص
  const mentionQuery = (inputValue.match(/(?:^|\s)@([\w\u0600-\u06FF]*)$/) || [])[1]
  const matchAgent = (e, q) => {
    const s = (q || '').toLowerCase()
    return e.handle.toLowerCase().includes(s) || (e.name || '').toLowerCase().includes(s)
  }
  const mentionMatches = mentionQuery === undefined ? [] : mentionOptions.filter((e) => matchAgent(e, mentionQuery)).slice(0, 6)

  // أوامر «/» (و«\» بلوحة المفاتيح العربية) في بداية الإدخال أو بعد مسافة تفتح قائمة الوكلاء
  const slashQuery = (inputValue.match(/(?:^|\s)[\/\\]([\w\u0600-\u06FF]*)$/) || [])[1]
  const slashMode = slashQuery !== undefined
  const menuOpen = slashMode || agentMenuOpen
  const visibleAgents = !menuOpen ? [] : slashMode
    ? mentionOptions.filter((e) => matchAgent(e, slashQuery)).slice(0, 8)
    : mentionOptions.slice(0, 8)

  useEffect(() => { setActiveIdx(0) }, [slashQuery, agentMenuOpen, mentionQuery])

  // إغلاق قائمة الزر عند النقر خارج منطقة الإنشاء
  useEffect(() => {
    if (!agentMenuOpen) return
    const close = (e) => {
      if (composerRef.current && !composerRef.current.contains(e.target)) setAgentMenuOpen(false)
    }
    document.addEventListener('mousedown', close)
    return () => document.removeEventListener('mousedown', close)
  }, [agentMenuOpen])

  const agentAvatar = (handle) => {
    try {
      const map = JSON.parse(sessionStorage.getItem('mwj_agent_avatars') || '{}')
      return map[handle]?.avatar_url || null
    } catch { return null }
  }

  const pickMention = (handle) => {
    setInputValue(inputValue.replace(/@([\w\u0600-\u06FF]*)$/, `@${handle} `))
    textareaRef.current?.focus()
  }

  // اختيار وكيل: من وضع «/» نستبدل الرمز، ومن الزر نلحق @handle مثل insertMention
  const pickAgent = (handle) => {
    if (slashMode) {
      setInputValue(inputValue.replace(/[\/\\]([\w\u0600-\u06FF]*)$/, `@${handle} `))
    } else {
      setInputValue((prev) => {
        const tag = `@${handle} `
        return prev.includes(tag) ? prev : (prev && !prev.endsWith(' ') ? `${prev} ${tag}` : `${prev}${tag}`)
      })
    }
    setAgentMenuOpen(false)
    setActiveIdx(0)
    textareaRef.current?.focus()
  }

  // الحقل يكبر مع النص حتى 200px ثم يتمرّر داخلياً
  useLayoutEffect(() => {
    const el = textareaRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, 200)}px`
  }, [inputValue])

  const handleKeyDown = (e) => {
    if (e.key === 'Escape') {
      if (menuOpen || mentionMatches.length > 0) {
        e.preventDefault()
        setAgentMenuOpen(false)
        setActiveIdx(0)
      }
      return
    }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      const n = menuOpen ? visibleAgents.length : mentionMatches.length
      if (n > 0) {
        e.preventDefault()
        setActiveIdx((i) => (i + (e.key === 'ArrowDown' ? 1 : n - 1)) % n)
      }
    }
  }

  const handleKeyPress = (e) => {
    if (e.key !== 'Enter' || e.shiftKey) return
    e.preventDefault()
    if (menuOpen && visibleAgents.length > 0) {
      pickAgent(visibleAgents[Math.min(activeIdx, visibleAgents.length - 1)].handle)
      return
    }
    if (!menuOpen && mentionMatches.length > 0) {
      pickMention(mentionMatches[Math.min(activeIdx, mentionMatches.length - 1)].handle)
      return
    }
    handleSendMessage()
  }

  const handleChooseImage = () => {
    setIsAttachOpen(false)
    imageInputRef.current?.click()
  }

  const handleChooseFile = () => {
    setIsAttachOpen(false)
    fileInputRef.current?.click()
  }

  const handleChooseCookies = () => {
    setIsAttachOpen(false)
    cookiesInputRef.current?.click()
  }

  const handleImageSelected = async (e) => {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (!file) return
    await onAttachImage?.(file)
  }

  const handleFileSelected = async (e) => {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (!file) return
    await onAttachFile?.(file)
  }

  const handleCookiesSelected = async (e) => {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (!file) return
    await onAttachCookies?.(file)
  }

  const agentItem = (e, i, onPick) => {
    const avatar = agentAvatar(e.handle)
    const active = i === activeIdx
    return (
      <button
        key={e.handle}
        type="button"
        onClick={() => onPick(e.handle)}
        onMouseEnter={() => setActiveIdx(i)}
        className={`w-full flex items-center gap-2.5 px-3 py-2 rounded-xl text-start hover:bg-white/60 dark:hover:bg-white/10 ${active ? 'bg-primary/5 ring-1 ring-primary/20' : ''}`}
      >
        <span className="size-8 rounded-full bg-primary/10 text-primary font-bold text-sm flex items-center justify-center overflow-hidden shrink-0">
          {avatar
            ? <img src={avatar} alt="" className="w-full h-full object-cover" />
            : (e.name || e.handle).charAt(0)}
        </span>
        <span className="min-w-0 flex-1">
          <span className="block text-sm font-semibold text-text-primary-light dark:text-text-primary-dark truncate">{e.name || e.handle}</span>
          <span className="block text-[11px] text-text-secondary-light dark:text-text-secondary-dark truncate">
            <span dir="ltr" className="inline-block">@{e.handle}</span>{e.role ? ` · ${e.role}` : ''}
          </span>
        </span>
        <span className={`size-2 rounded-full shrink-0 ${e.enabled ? 'bg-green-500' : 'bg-gray-400'}`} />
      </button>
    )
  }

  const agentMenu = (
    <div className="moj-glass-strong absolute bottom-full mb-2 start-0 z-30 w-[22rem] max-w-[calc(100vw-2rem)] rounded-2xl overflow-hidden">
      <div className="flex items-center justify-between gap-2 px-3 pt-2.5 pb-1.5">
        <span className="text-[11px] text-text-secondary-light dark:text-text-secondary-dark">اختر وكيلاً لتوجيه الرسالة إليه</span>
        <span className="px-1.5 py-0.5 rounded-md bg-primary/10 text-primary text-[11px] font-bold" dir="ltr">/</span>
      </div>
      <div className="max-h-64 overflow-y-auto px-1.5 pb-1.5">
        {visibleAgents.length === 0 ? (
          <p className="px-3 py-3 text-xs text-text-secondary-light dark:text-text-secondary-dark">
            لا يوجد وكلاء بعد — أضف وكيلاً من «إدارة الوكلاء»
          </p>
        ) : visibleAgents.map((e, i) => agentItem(e, i, pickAgent))}
      </div>
      <div className="border-t border-white/40 dark:border-white/10 p-1.5">
        <button
          type="button"
          onClick={() => {
            setAgentMenuOpen(false)
            window.dispatchEvent(new CustomEvent('mwj:open_agents', { detail: {} }))
          }}
          className="w-full flex items-center gap-2 px-3 py-2 rounded-xl text-start text-xs font-medium text-text-primary-light dark:text-text-primary-dark hover:bg-white/60 dark:hover:bg-white/10"
        >
          <Users size={14} className="text-primary" /> إدارة الوكلاء
        </button>
      </div>
    </div>
  )

  return (
    <div className="w-full bg-transparent moj-chat-row pt-3 pb-4">
      <div className="moj-chat-col">
        {!isConnected && (
          <p className="text-xs text-amber-700 dark:text-amber-300 mb-2">
            جارٍ إعادة الاتصال بالخادم… رسائلك تُحفظ وتُرسل تلقائياً عند عودته.
          </p>
        )}
        <div ref={composerRef} className="moj-glass-input [backdrop-filter:none] [-webkit-backdrop-filter:none] relative w-full p-2 rounded-[22px] focus-within:ring-2 focus-within:ring-primary/30 transition-colors duration-150">
          <textarea
            ref={textareaRef}
            value={inputValue}
            onChange={(e) => setInputValue(e.target.value)}
            onKeyPress={handleKeyPress}
            onKeyDown={handleKeyDown}
            className="w-full max-h-[200px] pt-2 pb-1 px-3 bg-transparent border-0 focus:ring-0 text-text-primary-light dark:text-text-primary-dark placeholder-text-secondary-light dark:placeholder-text-secondary-dark resize-none leading-relaxed outline-none text-sm"
            placeholder="وجّه فريقك… اكتب / لاختيار وكيل أو @ لمناداته"
            rows="1"
            style={{ minHeight: '44px' }}
          />

          <div className="flex items-center gap-1.5 px-1 pb-0.5">
            <div className="relative shrink-0">
              <button
                type="button"
                onClick={() => { setReadyOpen(false); setMemoryOpen(false); setIsAttachOpen((v) => !v) }}
                className="moj-pill moj-hover size-9 flex items-center justify-center text-text-secondary-light dark:text-text-secondary-dark hover:text-primary dark:hover:text-primary rounded-xl"
                title="إرفاق"
                aria-label="إرفاق"
              >
                <Paperclip size={17} />
              </button>

              {isAttachOpen && (
                <div className="moj-glass-strong absolute bottom-full mb-2 z-20 w-44 rounded-2xl overflow-hidden" style={{ insetInlineEnd: 0 }}>
                  <button
                    type="button"
                    onClick={handleChooseImage}
                    className="moj-hover w-full flex items-center gap-2 px-4 py-3 text-start hover:bg-gray-50 dark:hover:bg-gray-700 transition-colors"
                  >
                    <Image size={18} className="text-text-secondary-light dark:text-text-secondary-dark" />
                    <span className="text-sm font-medium text-text-primary-light dark:text-text-primary-dark">إرفاق صورة</span>
                  </button>
                  <button
                    type="button"
                    onClick={handleChooseFile}
                    className="moj-hover w-full flex items-center gap-2 px-4 py-3 text-start hover:bg-gray-50 dark:hover:bg-gray-700 transition-colors border-t border-border-light dark:border-border-dark"
                  >
                    <FileText size={18} className="text-text-secondary-light dark:text-text-secondary-dark" />
                    <span className="text-sm font-medium text-text-primary-light dark:text-text-primary-dark">إرفاق ملف</span>
                  </button>
                  <button
                    type="button"
                    onClick={handleChooseCookies}
                    className="moj-hover w-full flex items-center gap-2 px-4 py-3 text-start hover:bg-gray-50 dark:hover:bg-gray-700 transition-colors border-t border-border-light dark:border-border-dark"
                  >
                    <UserPlus size={18} className="text-primary" />
                    <span className="text-sm font-medium text-text-primary-light dark:text-text-primary-dark">إضافة حساب (كوكيز/CSV)</span>
                  </button>
                </div>
              )}

              <input
                ref={imageInputRef}
                type="file"
                accept="image/png,image/jpeg,image/webp"
                className="hidden"
                onChange={handleImageSelected}
              />
              <input
                ref={fileInputRef}
                type="file"
                accept="application/pdf,.pdf,application/msword,.doc,application/vnd.openxmlformats-officedocument.wordprocessingml.document,.docx,application/vnd.ms-excel,.xls,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,.xlsx"
                className="hidden"
                onChange={handleFileSelected}
              />
              <input
                ref={cookiesInputRef}
                type="file"
                accept=".json,application/json,.csv,text/csv"
                className="hidden"
                onChange={handleCookiesSelected}
              />
            </div>

            <button
              type="button"
              onClick={() => { setReadyOpen(false); setMemoryOpen(false); setAgentMenuOpen((v) => !v) }}
              aria-haspopup="listbox"
              aria-expanded={menuOpen}
              title="اختر وكيلاً — أو اكتب / في الرسالة"
              className="moj-pill moj-hover h-9 px-2.5 rounded-xl text-xs font-medium flex items-center gap-1.5 text-text-primary-light dark:text-text-primary-dark"
            >
              <GlassIcon size="sm"><Slash size={14} /></GlassIcon>
              <span className="hidden sm:inline">الوكلاء</span>
            </button>

            <ChatModelPicker placement="up" compact />

            <ReadyTasksMenu
              tasks={readyTasks}
              open={readyOpen}
              onToggle={() => { setIsAttachOpen(false); setAgentMenuOpen(false); setMemoryOpen(false); setReadyOpen((v) => !v) }}
              onClose={() => setReadyOpen(false)}
            />

            <CoordinatorMemoryMenu
              userId={memoryUserId}
              open={memoryOpen}
              onToggle={() => { setIsAttachOpen(false); setAgentMenuOpen(false); setReadyOpen(false); setMemoryOpen((v) => !v) }}
              onClose={() => setMemoryOpen(false)}
            />

            <div className="ms-auto" />

            <button
              onClick={handleSendMessage}
              disabled={!inputValue.trim()}
              title={!inputValue.trim() ? 'اكتب رسالة أولاً' : !isConnected ? 'تُرسل عند عودة الاتصال' : 'إرسال'}
              aria-label="إرسال"
              className={`moj-hover size-9 rounded-xl transition-colors duration-150 shrink-0 flex items-center justify-center ${
                inputValue.trim()
                  ? 'moj-primary text-white'
                  : 'bg-black/5 dark:bg-white/10 text-text-secondary-light dark:text-text-secondary-dark cursor-not-allowed'
              }`}
            >
              <Send size={17} />
            </button>
          </div>

          {menuOpen && agentMenu}
          {!menuOpen && mentionMatches.length > 0 && (
            <div className="moj-glass-strong absolute bottom-full mb-2 start-0 z-30 w-[22rem] max-w-[calc(100vw-2rem)] rounded-2xl overflow-hidden">
              <div className="max-h-64 overflow-y-auto px-1.5 py-1.5">
                {mentionMatches.map((e, i) => agentItem(e, i, pickMention))}
              </div>
            </div>
          )}
        </div>
        <div className="text-center mt-2">
          <p className="text-xs text-text-secondary-light dark:text-text-secondary-dark">
            قد يخطئ موج. تحقّق من المعلومات المهمة.
          </p>
        </div>
      </div>
    </div>
  )
}

export default MessageInput
