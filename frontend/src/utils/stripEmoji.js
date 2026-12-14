// يزيل الإيموجي الزخرفية من نص رسالة الوكيل عند العرض فقط (النسخ يبقى أصلياً).
// يطابق تسلسلات الإيموجي ذات التقديم الرسومي فقط، فيبقى © ® ™ → ✓ ★ • والأرقام
// والرموز العربية والرياضية. المحميّة لا تُمسّ: كتل ``` … ```، `كود` سطري،
// أسطر الاقتباس (> في أول السطر)، والمقاطع المقتبسة «…» “…” "…" فهي غالباً
// نص تغريدة معدّ للنشر.
const EMOJI = /(?:\p{Regional_Indicator}{2}|[0-9#*]\uFE0F?\u20E3|(?:\p{Emoji_Presentation}|\p{Extended_Pictographic}\uFE0F)(?:\p{Emoji_Modifier}|\uFE0F|[\u{E0020}-\u{E007F}])*(?:\u200D(?:\p{Emoji_Presentation}|\p{Extended_Pictographic})(?:\p{Emoji_Modifier}|\uFE0F)*)*)/gu

// إيموجي + المسافة الأفقية التي تليه (تُحذف معه حتى لا يتبقى فراغ زائد)
const EMOJI_WITH_SPACE = new RegExp(`${EMOJI.source}[ \t]*`, 'gu')

// مقاطع محمية داخل السطر: `كود` أو اقتباس «…» “…” "…"
const PROTECTED_SPAN = /(`[^`]*`|«[^»]*»|“[^”]*”|"[^"]*")/g

const cleanLine = (line) => {
  // أسطر الاقتباس (> أولاً) محمية كاملة
  if (/^\s*>/.test(line)) return line

  let removed = false
  const cleaned = line.split(PROTECTED_SPAN).map((seg, i) => {
    if (i % 2 === 1) return seg // مقطع محمي
    return seg.replace(EMOJI_WITH_SPACE, () => { removed = true; return '' })
  }).join('')

  if (!removed) return line
  // حافظ على المسافة البادئة الأصلية، وحّد الفراغات الداخلية، وقلّم النهاية
  const indent = cleaned.match(/^[ \t]*/)[0]
  const body = cleaned.slice(indent.length).replace(/[ \t]{2,}/g, ' ').trimEnd()
  // سطر أفرغته الإزالة يُسقط (null) حتى لا تتولّد أسطر فارغة جديدة
  return body === '' ? null : indent + body
}

export const stripDecorativeEmoji = (text) => {
  if (typeof text !== 'string' || text === '') return text
  // كتل الكود المسيّجة تخرج كاملة قبل معالجة الأسطر
  return text
    .split(/(```[\s\S]*?```)/g)
    .map((part) => {
      if (part.startsWith('```')) return part
      // أسطر أفرغتها الإزالة فقط تُسقط؛ الفارغة الأصلية تبقى
      return part.split('\n').map(cleanLine).filter((l) => l !== null).join('\n')
    })
    .join('')
}
