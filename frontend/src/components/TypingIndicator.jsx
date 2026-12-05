// مؤشر «يعمل» خفيف بأسلوب ChatGPT: نقاط متحركة + سطر حالة صامت يعكس المهمة الجارية
const TypingIndicator = ({ task }) => {
  const statusText = task?.phase_label
    ? `جارٍ ${task.phase_label}…`
    : task?.title
      ? `جارٍ العمل على: ${task.title}`
      : 'يفكّر…'
  const progress = typeof task?.progress === 'number' ? Math.max(0, Math.min(100, task.progress)) : null

  return (
    <div className="group flex w-full justify-start gap-4 md:gap-6 py-6 border-b border-transparent rounded-xl px-2 message-enter">
      <div className="shrink-0 flex flex-col items-center">
        <div className="bg-primary rounded-full size-10 flex items-center justify-center text-white font-bold">
          م
        </div>
      </div>
      <div className="flex flex-col gap-2 w-full min-w-0 items-start text-right">
        <div className="flex items-center gap-2 justify-start">
          <span className="text-sm font-semibold text-gray-900 dark:text-white">موج</span>
        </div>
        <div className="flex items-center gap-2 py-1 justify-start">
          <span className="flex gap-1">
            <span className="w-2 h-2 bg-primary rounded-full typing-dot"></span>
            <span className="w-2 h-2 bg-primary rounded-full typing-dot"></span>
            <span className="w-2 h-2 bg-primary rounded-full typing-dot"></span>
          </span>
          <span className="text-xs text-text-secondary-light dark:text-text-secondary-dark">{statusText}</span>
          {task?.done_actions ? (
            <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-primary/10 text-primary shrink-0">
              {task.done_actions} فعل نُفّذ على X
            </span>
          ) : null}
        </div>
        {progress !== null && (
          <div className="w-full max-w-[240px] h-0.5 rounded-full bg-primary/15 overflow-hidden">
            <div className="h-full bg-primary rounded-full transition-all duration-200" style={{ width: `${progress}%` }} />
          </div>
        )}
      </div>
    </div>
  )
}

export default TypingIndicator
