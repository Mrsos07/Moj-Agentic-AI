import { useEffect, useRef, useState } from 'react'
import { ImagePlus, Check } from 'lucide-react'

// حوار توليد صورة (أفاتار/غلاف) — علىGenerate تعيد مسار المعاينة أو ترمي خطأ
const ImageGenerateDialog = ({ kind, onClose, onGenerate, onUse, PreviewImage, triggerRef }) => {
  const [prompt, setPrompt] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [result, setResult] = useState(null)
  const busyRef = useRef(false)
  const taRef = useRef(null)

  useEffect(() => { taRef.current?.focus() }, [])

  const close = () => {
    onClose()
    triggerRef?.current?.focus()
  }

  const generate = async () => {
    if (busyRef.current) return
    busyRef.current = true
    setBusy(true)
    setError('')
    try {
      const url = await onGenerate(prompt.trim())
      setResult(url || null)
    } catch (e) {
      setResult(null)
      setError(e?.response?.data?.detail || e?.message || 'تعذّر التوليد — أعد المحاولة.')
    } finally {
      busyRef.current = false
      setBusy(false)
    }
  }

  const isAvatar = kind === 'avatar'
  const title = isAvatar ? 'توليد صورة شخصية' : 'توليد صورة الغلاف'
  const titleId = `img-gen-title-${kind}`

  return (
    <div className="moj-backdrop" onMouseDown={(e) => { if (e.target === e.currentTarget) close() }}>
      <div className="moj-dialog" role="dialog" aria-modal="true" aria-labelledby={titleId}
        onKeyDown={(e) => { if (e.key === 'Escape') { e.stopPropagation(); close() } }}>
        <h3 id={titleId} className="text-sm font-bold text-text-primary-light dark:text-text-primary-dark mb-3">
          {title}
        </h3>
        <textarea ref={taRef} rows={2} value={prompt} disabled={busy}
          onChange={(e) => setPrompt(e.target.value)}
          placeholder="صف الصورة المطلوبة (اختياري)"
          className="moj-field w-full text-sm px-3 py-2 resize-none" />
        {error && <p role="alert" className="mt-2 text-[11px] text-red-600 dark:text-red-400">{error}</p>}
        {result && (
          <div className="mt-3 flex justify-center">
            {isAvatar ? (
              <div className="size-32 rounded-full overflow-hidden border-4 border-white/90 dark:border-white/20 bg-primary/10">
                <PreviewImage src={result} alt="معاينة الصورة" className="w-full h-full object-cover" />
              </div>
            ) : (
              <div className="w-full aspect-[3/1] rounded-xl overflow-hidden border border-white/60 dark:border-white/10 bg-primary/10">
                <PreviewImage src={result} alt="معاينة الغلاف" className="w-full h-full object-cover" />
              </div>
            )}
          </div>
        )}
        <p className="mt-2 text-[10px] text-text-secondary-light dark:text-text-secondary-dark">
          صور المعاينة صالحة لمدة ساعة — احفظ قبل انتهائها.
        </p>
        <div className="mt-3 flex items-center gap-2 flex-wrap">
          <button type="button" onClick={generate} disabled={busy}
            className={`moj-btn moj-btn-sm ${result ? 'moj-btn-secondary' : 'moj-btn-primary'}`}>
            {busy
              ? <span className="w-3.5 h-3.5 border-2 border-primary dark:border-white border-t-transparent rounded-full animate-spin" />
              : <ImagePlus size={14} />}
            {busy ? 'جارٍ التوليد… قد يستغرق حتى دقيقتين' : (result ? 'إعادة التوليد' : 'توليد')}
          </button>
          <button type="button" disabled={!result || busy}
            onClick={() => { onUse(result); close() }}
            className="moj-btn moj-btn-primary moj-btn-sm">
            <Check size={14} />
            استخدام الصورة
          </button>
          <button type="button" onClick={close} disabled={busy}
            className="moj-btn moj-btn-ghost moj-btn-sm">
            إلغاء
          </button>
        </div>
      </div>
    </div>
  )
}

export default ImageGenerateDialog
