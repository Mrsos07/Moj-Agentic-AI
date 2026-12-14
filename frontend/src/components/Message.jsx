import usePrivateMedia from '../hooks/usePrivateMedia'
import { stripDecorativeEmoji } from '../utils/stripEmoji'
import { FiCopy, FiRefreshCw, FiThumbsUp, FiThumbsDown } from 'react-icons/fi'
import { User } from 'lucide-react'

const Message = ({ message }) => {
  const path = message?.attachment?.url || ''
  const privateURL = usePrivateMedia(path)
  const formatTime = (timestamp) => {
    const date = new Date(timestamp)
    return date.toLocaleTimeString('ar-SA', { hour: '2-digit', minute: '2-digit' })
  }

  const copyToClipboard = (text) => {
    navigator.clipboard.writeText(text)
  }

  const formatMessage = (text) => {
    // معالجة الحالة التي يكون فيها النص null أو undefined
    if (!text || text === null || text === undefined) {
      return ''
    }
    
    const codeBlockRegex = /```(\w+)?\n([\s\S]*?)```/g
    const inlineCodeRegex = /`([^`]+)`/g
    
    let formatted = text
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/\n/g, '<br>')
      .replace(/\*\*([^*\n]+?)\*\*/g, '<strong class="font-semibold">$1</strong>')

    formatted = formatted.replace(codeBlockRegex, (match, lang, code) => {
      return `
        <div class="rounded-lg overflow-hidden border border-gray-200 dark:border-gray-700 bg-gray-50 dark:bg-gray-900 my-2" dir="rtl" style="text-align:right;">
          <div class="flex items-center justify-between px-4 py-2 bg-gray-100 dark:bg-gray-800 border-b border-gray-200 dark:border-gray-700">
            <span class="text-xs font-mono text-gray-500 dark:text-gray-400">${lang || 'code'}</span>
            <button class="text-xs text-gray-500 hover:text-primary transition-colors">نسخ الكود</button>
          </div>
          <div class="p-4 overflow-x-auto">
            <pre class="text-sm font-mono text-gray-800 dark:text-gray-300 leading-relaxed"><code>${code.trim()}</code></pre>
          </div>
        </div>
      `
    })
    
    formatted = formatted.replace(inlineCodeRegex, '<code class="font-mono text-sm bg-gray-100 dark:bg-gray-800 px-2 py-1 rounded border border-gray-200 dark:border-gray-700">$1</code>')
    
    return formatted
  }

  const renderAttachment = () => {
    const att = message?.attachment
    if (!att) return null

    const url = privateURL
    if (!url) return <span>المرفق غير متاح حاليًا</span>

    if (att.kind === 'image') {
      return (
        <div className="mt-2 w-full">
          <a href={url} target="_blank" rel="noreferrer">
            <img
              src={url}
              alt={att.original_name || 'image'}
              className="max-w-full w-auto max-h-[320px] rounded-xl border border-border-light dark:border-border-dark"
              loading="lazy"
            />
          </a>
        </div>
      )
    }

    return (
      <div className="mt-2">
        <a
          href={url}
          download={att.original_name || "attachment"}
          target="_blank"
          rel="noreferrer"
          className="inline-flex items-center gap-2 px-4 py-2 rounded-xl border border-border-light dark:border-border-dark bg-card-light dark:bg-card-dark hover:bg-gray-50 dark:hover:bg-gray-800 transition-colors text-sm"
        >
          <span className="font-medium">{att.original_name || 'ملف'}</span>
          <span className="text-xs text-text-secondary-light dark:text-text-secondary-dark">تحميل</span>
        </a>
      </div>
    )
  }

  if (message.type === 'user') {
    return (
      <div className="group flex w-full justify-start gap-3 md:gap-4 py-5 border-b border-transparent rounded-xl px-2 message-enter">
        <div className="shrink-0 flex flex-col items-center">
          <div className="bg-primary rounded-full size-10 flex items-center justify-center text-white">
            <User size={18} aria-hidden />
          </div>
        </div>
        <div className="flex flex-col gap-2 w-full max-w-[80%] items-start text-right">
          <div className="flex items-center gap-2 justify-start self-start w-full">
            <span className="text-sm font-semibold text-gray-900 dark:text-white">أنت</span>
            <span className="text-[11px] text-text-secondary-light dark:text-text-secondary-dark">{formatTime(message.timestamp)}</span>
          </div>
          <div className="bg-primary/10 dark:bg-primary/20 text-gray-900 dark:text-gray-100 px-5 py-3.5 rounded-2xl rounded-tr-sm text-[15px] leading-7 text-right self-start w-fit max-w-full">
            {message.content}
            {renderAttachment()}
          </div>
        </div>
      </div>
    )
  }

  return (
    <div className="group flex w-full justify-start gap-3 md:gap-4 py-5 border-b border-transparent rounded-xl px-2 message-enter">
      <div className="shrink-0 flex flex-col items-center">
        <div className="bg-primary rounded-full size-10 flex items-center justify-center text-white font-bold">
          م
        </div>
      </div>
      <div className="flex flex-col gap-3 w-full min-w-0 items-start text-right max-w-[80%]">
        <div className="flex items-center gap-2 justify-start self-start w-full">
          <span className="text-sm font-semibold text-gray-900 dark:text-white">
            {message.type === 'error' ? 'خطأ' : 'موج'}
          </span>
          <span className="text-[11px] text-text-secondary-light dark:text-text-secondary-dark">{formatTime(message.timestamp)}</span>
        </div>
        <div
          className="text-[15px] leading-7 text-gray-800 dark:text-gray-200 font-normal space-y-4 text-right self-start w-full [&_strong]:text-text-primary-light dark:[&_strong]:text-text-primary-dark [&_strong]:font-semibold"
          dangerouslySetInnerHTML={{ __html: formatMessage(stripDecorativeEmoji(message.content)) }}
        />
        {renderAttachment()}
        {message.type !== 'error' && (
          <div className="flex items-center gap-2 mt-1 opacity-0 group-hover:opacity-100 transition-opacity justify-start">
            <button 
              onClick={() => copyToClipboard(message.content)}
              className="p-1.5 text-gray-400 hover:text-gray-600 dark:hover:text-gray-200 rounded hover:bg-gray-100 dark:hover:bg-gray-800 transition-colors"
              title="نسخ"
            >
              <FiCopy size={18} />
            </button>
            <button className="p-1.5 text-gray-400 hover:text-gray-600 dark:hover:text-gray-200 rounded hover:bg-gray-100 dark:hover:bg-gray-800 transition-colors" title="إعادة توليد">
              <FiRefreshCw size={18} />
            </button>
            <button className="p-1.5 text-gray-400 hover:text-gray-600 dark:hover:text-gray-200 rounded hover:bg-gray-100 dark:hover:bg-gray-800 transition-colors" title="إعجاب">
              <FiThumbsUp size={18} />
            </button>
            <button className="p-1.5 text-gray-400 hover:text-gray-600 dark:hover:text-gray-200 rounded hover:bg-gray-100 dark:hover:bg-gray-800 transition-colors" title="عدم إعجاب">
              <FiThumbsDown size={18} />
            </button>
          </div>
        )}
      </div>
    </div>
  )
}

export default Message
