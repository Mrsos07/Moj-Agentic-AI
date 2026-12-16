"""معالجة النص العربي والإنجليزي: تطبيع، تنظيف، ترميز، كلمات توقف."""
from __future__ import annotations

import re
from collections import Counter
from urllib.parse import urlparse

_DIACRITICS = re.compile(r"[ؐ-ًؚ-ٰٟۖ-ۭـ]")
_URL = re.compile(r"https?://\S+|www\.\S+", re.I)
_MENTION = re.compile(r"@\w{1,15}")
_HASHTAG = re.compile(r"#([\w؀-ۿ_]+)")
_NON_WORD = re.compile(r"[^A-Za-z0-9_ء-ي٠-٩ٱ-ۓ\s]|[،؛؟]")
_SPACES = re.compile(r"\s+")
_REPEAT = re.compile(r"(.)\1{2,}")
_ARABIC_CHAR = re.compile(r"[؀-ۿ]")
_LATIN_CHAR = re.compile(r"[A-Za-z]")
_EMOJI = re.compile(r"[\U0001F300-\U0001FAFF☀-➿]")

AR_STOP = set("""
في من على الى إلى عن مع هذا هذه ذلك تلك التي الذي الذين اللي ما لا لم لن ان أن إن كان كانت يكون تكون هو هي هم هن انا أنا انت أنت نحن
و او أو ثم بل لكن حتى اذا إذا لو قد كل بعض غير بين عند عندي عندك له لها لهم لي لك به بها فيه فيها منه منها عليه عليها كما هل يا اي أي ايش وش
ليش ليه كيف متى وين مو مب ماهو مش بس يعني والله اللهم الله شي شيء هذي ذا ذي كذا عشان علشان لان لأن الان الآن اليوم بعد قبل فوق تحت هنا هناك
هنالك ايضا أيضا جدا مره مرة حق حقت الى اللى انه أنه انها أنها انهم وهو وهي فهو فهي ولا وما ولم ولن وان وأن فقط كانوا يكونوا تم يتم ذات نفس
عبر ضد حول خلال منذ دون بدون لدى لدي امام أمام وكل وفي ومن وعلى عليهم عليكم لكم لنا منا فينا بنا اللي يلي راح رح بكل لكل اكثر أكثر اقل أقل
ترى تراه صار صارت يصير طيب خلاص ابد أبد حتي علي الي هاذا هاذي وش وشو ايه إيه لا نعم ايوه
""".split())

EN_STOP = set("""
the a an and or but if then of to in on at for from by with about as is are was were be been being this that these those it its
i you he she we they them his her our your my me not no yes do does did have has had will would can could should may might just
so than too very also more most some any all each what which who whom when where why how rt via amp
""".split())


def normalize(text: str) -> str:
    """تطبيع عربي خفيف: حذف التشكيل والتطويل وتوحيد الألف والياء والتاء المربوطة."""
    if not text:
        return ""
    t = _DIACRITICS.sub("", text)
    t = re.sub("[إأآٱ]", "ا", t)
    t = t.replace("ى", "ي").replace("ة", "ه").replace("ؤ", "و").replace("ئ", "ي")
    return t.lower()


def strip_noise(text: str, keep_hashtag_words: bool = True) -> str:
    """حذف الروابط والإشارات، مع إبقاء كلمات الهاشتاق اختيارياً."""
    t = _URL.sub(" ", text or "")
    t = _MENTION.sub(" ", t)
    if keep_hashtag_words:
        t = _HASHTAG.sub(lambda m: " " + m.group(1).replace("_", " ") + " ", t)
    else:
        t = _HASHTAG.sub(" ", t)
    return _SPACES.sub(" ", t).strip()


def clean_for_embedding(text: str, drop_tags: set[str] | None = None) -> str:
    """نص نظيف للتضمين. drop_tags: هاشتاقات تُحذف (مثل هاشتاق البحث نفسه حتى لا يطغى)."""
    t = text or ""
    if drop_tags:
        def repl(m):
            return " " if normalize(m.group(1)) in drop_tags else " " + m.group(1).replace("_", " ") + " "
        t = _HASHTAG.sub(repl, _MENTION.sub(" ", _URL.sub(" ", t)))
        t = _SPACES.sub(" ", t).strip()
    else:
        t = strip_noise(t)
    return _REPEAT.sub(r"\1\1", t)


def tokens(text: str, drop_tags: set[str] | None = None) -> list[str]:
    t = normalize(clean_for_embedding(text, drop_tags))
    t = _NON_WORD.sub(" ", t)
    out = []
    for w in t.split():
        if len(w) < 2 or w.isdigit():
            continue
        if w in AR_STOP or w in EN_STOP:
            continue
        # إزالة أداة التعريف وحروف العطف الملتصقة للمقارنة
        for pre in ("وال", "بال", "لل", "فال", "كال", "ال"):
            if w.startswith(pre) and len(w) - len(pre) >= 3:
                w = w[len(pre):]
                break
        if w in AR_STOP:
            continue
        out.append(w)
    return out


def dedupe_key(text: str) -> str:
    """مفتاح لاكتشاف النصوص المتطابقة تقريباً (بعد حذف الروابط والإشارات والهاشتاقات والأرقام)."""
    t = normalize(strip_noise(text, keep_hashtag_words=False))
    t = _NON_WORD.sub(" ", t)
    t = re.sub(r"\d+", " ", t)
    return _SPACES.sub(" ", t).strip()


def extract_hashtags(text: str) -> list[str]:
    return [m for m in _HASHTAG.findall(text or "")]


def extract_urls(text: str) -> list[str]:
    return [u.rstrip(".,)،") for u in _URL.findall(text or "")]


def extract_mentions(text: str) -> list[str]:
    return [m[1:] for m in _MENTION.findall(text or "")]


def domain_of(url: str) -> str:
    try:
        host = urlparse(url if "://" in url else "http://" + url).netloc.lower()
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def detect_lang(text: str) -> str:
    t = strip_noise(text or "", keep_hashtag_words=False)
    ar, la = len(_ARABIC_CHAR.findall(t)), len(_LATIN_CHAR.findall(t))
    if ar + la == 0:
        return "und"
    if ar >= 2 * la:
        return "ar"
    if la >= 2 * ar:
        return "en"
    return "mixed"


def is_question(text: str) -> bool:
    t = strip_noise(text or "", keep_hashtag_words=False)
    if "؟" in t or "?" in t:
        return True
    first = normalize(t).split()[:1]
    return bool(first) and first[0] in {"هل", "ليش", "ليه", "كيف", "متي", "وين", "وش", "ايش", "لماذا", "ماذا", "من"}


def emoji_count(text: str) -> int:
    return len(_EMOJI.findall(text or ""))


def top_terms(docs_tokens: list[list[str]], n: int = 10) -> list[tuple[str, int]]:
    c: Counter = Counter()
    for toks in docs_tokens:
        c.update(set(toks))
    return c.most_common(n)


def matches_keywords(text: str, keywords: list[str]) -> bool:
    t = normalize(text or "")
    return any(normalize(k) in t for k in keywords if k)


def query_terms(query: str) -> tuple[set[str], list[str]]:
    """يفصل الهاشتاقات عن الكلمات في نص الاستعلام. يعيد (هاشتاقات مطبّعة، كلمات مطبّعة)."""
    tags = {normalize(h) for h in extract_hashtags(query)}
    rest = _HASHTAG.sub(" ", query)
    words = [normalize(w) for w in re.split(r"\s+", rest) if w.strip() and w.upper() not in {"OR", "AND"}]
    return tags, words
