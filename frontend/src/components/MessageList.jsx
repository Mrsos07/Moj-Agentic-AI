import Message from './Message'
import TypingIndicator from './TypingIndicator'
import logoLight from '../assets/logos/logo-light.png'

// «اقتراحات سريعة» أُزيلت من داخل الشات (طلب المالك 2026-12-21) — المهام الجاهزة في شريط صندوق الكتابة
const MessageList = ({ messages, isTyping, workingTask, messagesEndRef }) => {
  return (
    <div className="flex-1 overflow-y-auto w-full moj-chat-row moj-chat-row-scroll py-4 md:py-6 pb-2">
      <div className="moj-chat-col min-h-full flex flex-col">
        <div className="moj-glass rounded-[22px] p-5 md:p-6 flex-1 flex flex-col">
          {messages.length === 0 ? (
            <div className="flex-1 flex flex-col items-center justify-center py-16 text-center">
              <div className="bg-primary rounded-full size-16 flex items-center justify-center text-white font-bold shadow-md mb-6">
                <img src={logoLight} alt="" className="h-8 w-auto" />
              </div>
              <h3 className="text-2xl font-bold text-text-primary-light dark:text-text-primary-dark mb-3">مرحباً بك في موج</h3>
              <p className="text-text-secondary-light dark:text-text-secondary-dark max-w-md">
                أدير فريق وكلائك على X من هنا. كيف أساعدك اليوم؟
              </p>
            </div>
          ) : (
            <>
              {messages.map((message) => (
                <Message key={message.id} message={message} />
              ))}

              {(isTyping || workingTask) && <TypingIndicator task={workingTask} />}
            </>
          )}
          <div ref={messagesEndRef} />
        </div>
      </div>
    </div>
  )
}

export default MessageList
