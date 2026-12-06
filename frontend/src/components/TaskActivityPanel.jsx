import { useState } from 'react'
import {
  ListChecks, ChevronDown, Clock, Loader2, CheckCircle2, XCircle, Ban,
  Info, AlertTriangle, FlaskConical, Square, Play, RotateCcw, Hourglass, ExternalLink, HelpCircle, Undo2,
} from 'lucide-react'

/**
 * @typedef {'queued'|'running'|'waiting'|'succeeded'|'failed'|'cancelled'|'partial'|'interrupted'|'resumed'} TaskStatus
 * @typedef {'info'|'success'|'warning'|'error'} EventLevel
 * @typedef {{ id:string, title:string, status:TaskStatus, progress?:number, startedAt?:string, finishedAt?:string }} TaskView
 * @typedef {{ id:string, handle:string, status:string, url?:string, error?:string }} StepView
 * @typedef {{ id:string, taskId:string, title:string, status?:TaskStatus, detail?:string, timestamp?:string, level?:EventLevel, resumable?:boolean, steps?:StepView[] }} TaskEventView
 * @param {{ task?: TaskView|null, events?: TaskEventView[], sourceState?: 'unbound'|'loading'|'ready'|'disconnected'|'error', isDemo?: boolean, defaultOpen?: boolean, onStartDemo?: () => void, onEndDemo?: () => void, onResume?: (taskId:string) => void, onDismiss?: (taskId:string) => void }} props
 */

export const STATUS = {
  queued:      { label: 'بانتظار التنفيذ', Icon: Clock, cls: 'text-text-secondary-light dark:text-text-secondary-dark' },
  running:     { label: 'جارٍ التنفيذ',   Icon: Loader2, cls: 'text-primary dark:text-blue-300' },
  waiting:     { label: 'بانتظار حدث (موافقة/موعد)', Icon: Hourglass, cls: 'text-amber-600 dark:text-amber-400' },
  succeeded:   { label: 'اكتملت',        Icon: CheckCircle2, cls: 'text-green-600 dark:text-green-400' },
  failed:      { label: 'تعذّر التنفيذ',  Icon: XCircle, cls: 'text-red-600 dark:text-red-400' },
  cancelled:   { label: 'أُلغيت',        Icon: Ban, cls: 'text-text-secondary-light dark:text-text-secondary-dark' },
  partial:     { label: 'اكتملت جزئياً', Icon: AlertTriangle, cls: 'text-amber-600 dark:text-amber-400' },
  interrupted: { label: 'مقطوعة — بانتظار قرارك', Icon: AlertTriangle, cls: 'text-amber-600 dark:text-amber-400' },
  resumed:     { label: 'استُؤنفت',      Icon: RotateCcw, cls: 'text-text-secondary-light dark:text-text-secondary-dark' },
}

// حالات خطوات الحملة (workflow_steps) ← وسم + فعل آمن متاح
const STEP = {
  SUCCEEDED: { label: 'نُفّذت', Icon: CheckCircle2, cls: 'text-green-600 dark:text-green-400' },
  FAILED:    { label: 'فشلت', Icon: XCircle, cls: 'text-red-600 dark:text-red-400', retry: true },
  TIMED_OUT: { label: 'انتهت المهلة', Icon: Clock, cls: 'text-amber-600 dark:text-amber-400', retry: true },
  UNKNOWN:   { label: 'غير مؤكدة — تحقق من الحساب', Icon: HelpCircle, cls: 'text-amber-600 dark:text-amber-400', retry: 'verify' },
  CANCELLED: { label: 'أُلغيت', Icon: Ban, cls: 'text-text-secondary-light dark:text-text-secondary-dark' },
  PENDING:   { label: 'بالانتظار', Icon: Clock, cls: 'text-text-secondary-light dark:text-text-secondary-dark' },
  DISPATCHED:{ label: 'قيد التنفيذ', Icon: Loader2, cls: 'text-primary dark:text-blue-300' },
}

function CampaignSteps({ ev, disabled, onAction }) {
  const steps = ev.steps || []
  const finished = !['running', 'waiting', 'queued'].includes(ev.status)
  const anyPosted = steps.some((s) => s.status === 'SUCCEEDED' && s.url)
  return (
    <div className="mt-1.5">
      <ul className="flex flex-col gap-1" aria-label="خطوات الحملة">
        {steps.map((s) => {
          const st = STEP[s.status] || STEP.PENDING
          return (
            <li key={s.id || s.handle} className="flex flex-wrap items-center gap-1.5 text-xs">
              <st.Icon size={13} aria-hidden className={`${st.cls} ${s.status === 'DISPATCHED' ? 'animate-spin motion-reduce:animate-none' : ''}`} />
              <span dir="ltr" className="font-medium text-text-primary-light dark:text-text-primary-dark">@{s.handle}</span>
              <span className={st.cls}>{st.label}</span>
              {s.url && (
                <a href={s.url} target="_blank" rel="noopener noreferrer"
                   className="inline-flex items-center gap-0.5 text-primary hover:underline focus-visible:ring-2 focus-visible:ring-primary/60 rounded">
                  <ExternalLink size={11} aria-hidden />الرابط<span className="sr-only"> (يفتح في نافذة جديدة)</span>
                </a>
              )}
              {s.error && <span className="basis-full ps-5 text-[11px] text-red-600 dark:text-red-400 break-words">السبب: {s.error}</span>}
              {st.retry && onAction && s.id && (
                <button type="button" disabled={disabled}
                  onClick={() => {
                    if (st.retry === 'verify' && !window.confirm(`افتح حساب @${s.handle} على X وتأكد أن الفعل لم يُنشر.
هل تؤكد أنه لم يُنشر؟ (التكرار قد ينشر مرتين)`)) return
                    onAction(ev.taskId, 'retry', s.id, { verified_not_posted: st.retry === 'verify' })
                  }}
                  className="moj-pill moj-hover inline-flex items-center gap-1 h-6 px-2 rounded-lg text-[11px] font-medium text-text-primary-light dark:text-text-primary-dark disabled:opacity-40">
                  <RotateCcw size={11} aria-hidden />إعادة هذه الخطوة
                </button>
              )}
            </li>
          )
        })}
      </ul>
      {onAction && (
        <div className="mt-1.5 flex items-center gap-2">
          {!finished && (
            <button type="button" disabled={disabled} onClick={() => window.confirm('إيقاف الخطوات التي لم تبدأ بعد؟') && onAction(ev.taskId, 'cancel')}
              className="moj-pill moj-hover inline-flex items-center gap-1 h-7 px-3 rounded-lg text-xs font-medium text-text-primary-light dark:text-text-primary-dark disabled:opacity-40">
              <Ban size={12} aria-hidden />إلغاء الحملة
            </button>
          )}
          {finished && anyPosted && (
            <button type="button" disabled={disabled}
              onClick={() => window.confirm('حذف منشورات هذه الحملة من X؟ يُطلب منك تأكيد كل حذف في الموافقات.') && onAction(ev.taskId, 'compensate')}
              className="moj-pill moj-hover inline-flex items-center gap-1 h-7 px-3 rounded-lg text-xs font-medium text-red-600 dark:text-red-400 disabled:opacity-40">
              <Undo2 size={12} aria-hidden />التراجع (حذف المنشورات)
            </button>
          )}
        </div>
      )}
    </div>
  )
}

const LEVEL_ICONS = {
  info: Info,
  success: CheckCircle2,
  warning: AlertTriangle,
  error: XCircle,
}
const LEVEL_CLS = {
  info: 'text-text-secondary-light dark:text-text-secondary-dark',
  success: 'text-green-600 dark:text-green-400',
  warning: 'text-amber-600 dark:text-amber-400',
  error: 'text-red-600 dark:text-red-400',
}

const fmtTime = (ts) => {
  const d = new Date(ts)
  if (Number.isNaN(d.getTime())) return null
  return d.toLocaleTimeString('ar-SA', { hour: '2-digit', minute: '2-digit' })
}

export default function TaskActivityPanel({
  task = null,
  events = [],
  sourceState = 'unbound',
  isDemo = false,
  defaultOpen = true,
  onStartDemo = null,
  onEndDemo = null,
  onResume = null,
  onDismiss = null,
  onWorkflowAction = null,
}) {
  const [open, setOpen] = useState(defaultOpen)

  const badge = (() => {
    if (sourceState === 'unbound') return 'غير مربوط'
    if (sourceState === 'loading') return 'جارٍ التحميل'
    if (sourceState === 'disconnected') return 'انقطع مصدر البيانات'
    if (sourceState === 'error') return 'تعذّر تحميل السجل'
    return task ? STATUS[task.status]?.label || task.status : 'لا توجد مهمة حالياً'
  })()

  const TaskIcon = task ? STATUS[task.status]?.Icon : null

  return (
    <section className="moj-glass rounded-[22px] p-4 shrink-0" aria-label="سجل التنفيذ">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-2">
        <ListChecks size={18} className="text-primary shrink-0" aria-hidden />
        <h3 className="text-sm font-bold whitespace-nowrap text-text-primary-light dark:text-text-primary-dark">سجل التنفيذ</h3>

        <span className="moj-pill inline-flex items-center gap-1 h-6 px-2 rounded-lg text-[11px] font-medium whitespace-nowrap text-text-primary-light dark:text-text-primary-dark">
          {TaskIcon && (
            <TaskIcon
              size={12}
              aria-hidden
              className={`${STATUS[task.status].cls} ${task.status === 'running' ? 'animate-spin motion-reduce:animate-none' : ''}`}
            />
          )}
          {badge}
        </span>

        {isDemo && (
          <span className="inline-flex items-center gap-1 h-6 px-2 rounded-lg text-[11px] font-medium whitespace-nowrap bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-300">
            <FlaskConical size={12} aria-hidden />
            بيانات تجريبية<span className="hidden sm:inline"> — ليست حالة فعلية</span>
          </span>
        )}

        <div className="ms-auto flex items-center gap-2 shrink-0">
          {sourceState === 'unbound' && !isDemo && onStartDemo && (
            <button
              type="button"
              onClick={onStartDemo}
              className="moj-pill moj-hover h-8 px-3 rounded-xl text-xs font-medium text-text-primary-light dark:text-text-primary-dark"
            >
              عرض مثال تجريبي
            </button>
          )}
          {isDemo && onEndDemo && (
            <button
              type="button"
              onClick={onEndDemo}
              className="moj-pill moj-hover inline-flex items-center gap-1 h-8 px-3 rounded-xl text-xs font-medium text-text-primary-light dark:text-text-primary-dark"
            >
              <Square size={11} aria-hidden />
              إنهاء المعاينة
            </button>
          )}
          <button
            type="button"
            onClick={() => setOpen((v) => !v)}
            className="moj-pill moj-hover size-8 inline-flex items-center justify-center rounded-xl text-text-secondary-light dark:text-text-secondary-dark"
            aria-expanded={open}
            aria-controls="task-activity-body"
            aria-label={open ? 'طيّ سجل التنفيذ' : 'فتح سجل التنفيذ'}
          >
            <span className="moj-icon inline-flex"><ChevronDown size={16} className={`transition-transform ${open ? '' : 'rotate-180'}`} aria-hidden /></span>
          </button>
        </div>
      </div>

      {open && (
        <div id="task-activity-body" className="mt-3">
          {sourceState === 'unbound' && (
            <p className="text-xs text-text-secondary-light dark:text-text-secondary-dark">
              سجل التنفيذ جاهز. ستظهر حالة المهمة وأحداثها بعد ربط مصدر البيانات.
            </p>
          )}

          {sourceState === 'disconnected' && (
            <p className="text-xs text-amber-700 dark:text-amber-300">
              انقطع الاتصال بمصدر السجل. ستُستأنف الأحداث عند عودته.
            </p>
          )}

          {sourceState === 'error' && (
            <p className="text-xs text-red-600 dark:text-red-400">
              تعذّر تحميل سجل التنفيذ.
            </p>
          )}

          {sourceState === 'loading' && (
            <div className="flex flex-col gap-2" aria-hidden>
              {[0, 1, 2].map((i) => (
                <div key={i} className="h-9 rounded-xl bg-black/[0.04] dark:bg-white/[0.06] animate-pulse" />
              ))}
            </div>
          )}

          {(sourceState === 'ready' || sourceState === 'disconnected') && (
            <>
              {task && (
                <div className="mb-3">
                  <div className="flex items-center gap-2">
                    <span className="text-sm font-medium text-text-primary-light dark:text-text-primary-dark">{task.title}</span>
                  </div>
                  {typeof task.progress === 'number' && (
                    <div
                      className="mt-2 h-1.5 rounded-full bg-black/[0.06] dark:bg-white/[0.08] overflow-hidden"
                      role="progressbar"
                      aria-valuenow={Math.max(0, Math.min(100, task.progress))}
                      aria-valuemin={0}
                      aria-valuemax={100}
                      aria-label="تقدّم المهمة"
                    >
                      <div
                        className="h-full rounded-full bg-primary transition-[width] duration-300"
                        style={{ width: `${Math.max(0, Math.min(100, task.progress))}%` }}
                      />
                    </div>
                  )}
                </div>
              )}

              {events.length === 0 ? (
                <p className="text-xs text-text-secondary-light dark:text-text-secondary-dark">لا توجد أحداث بعد.</p>
              ) : (
                <ol
                  role="log"
                  aria-live="polite"
                  aria-relevant="additions"
                  className="max-h-[260px] overflow-y-auto flex flex-col gap-2"
                >
                  {events.map((ev) => {
                    const LvlIcon = LEVEL_ICONS[ev.level || 'info'] || Info
                    const time = fmtTime(ev.timestamp)
                    return (
                      <li key={ev.id} className="flex items-start gap-2">
                        <LvlIcon size={16} aria-hidden className={`mt-0.5 shrink-0 ${LEVEL_CLS[ev.level || 'info']}`} />
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center gap-2">
                            <span className="text-sm font-medium text-text-primary-light dark:text-text-primary-dark">{ev.title}</span>
                            {time && (
                              <span dir="ltr" className="text-[11px] text-text-secondary-light dark:text-text-secondary-dark shrink-0">
                                {time}
                              </span>
                            )}
                          </div>
                          {ev.detail && (
                            <p className="text-xs text-text-secondary-light dark:text-text-secondary-dark break-words leading-relaxed">
                              {ev.detail}
                            </p>
                          )}
                          {ev.steps && ev.steps.length > 0 && (
                            <CampaignSteps ev={ev} disabled={sourceState !== 'ready'} onAction={onWorkflowAction} />
                          )}
                          {ev.resumable && (onResume || onDismiss) && (
                            <div className="mt-1.5 flex items-center gap-2">
                              {onResume && (
                                <button
                                  type="button"
                                  onClick={() => onResume(ev.taskId)}
                                  disabled={sourceState !== 'ready'}
                                  className="moj-primary inline-flex items-center gap-1 h-7 px-3 rounded-lg text-xs font-medium text-white disabled:opacity-40"
                                >
                                  <Play size={12} aria-hidden />
                                  استئناف
                                </button>
                              )}
                              {onDismiss && (
                                <button
                                  type="button"
                                  onClick={() => onDismiss(ev.taskId)}
                                  disabled={sourceState !== 'ready'}
                                  className="moj-pill moj-hover h-7 px-3 rounded-lg text-xs font-medium text-text-primary-light dark:text-text-primary-dark disabled:opacity-40"
                                >
                                  تجاهل
                                </button>
                              )}
                            </div>
                          )}
                        </div>
                      </li>
                    )
                  })}
                </ol>
              )}
            </>
          )}
        </div>
      )}
    </section>
  )
}
