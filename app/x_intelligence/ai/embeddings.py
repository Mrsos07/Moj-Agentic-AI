"""التضمين الدلالي بمزوّد قابل للتغيير.

- openai: واجهة /embeddings المتوافقة (OpenRouter وغيره)
- ollama: /api/embed بنموذج محلي متعدد اللغات مثل bge-m3
- local: تضمين معجمي محلي (n-grams حرفية مجزّأة) يعمل بلا أي نموذج. أقل دقة دلالياً ويُذكر ذلك في المخرجات
- auto: يجرّب المزوّد المضبوط ثم يتراجع إلى local
"""
from __future__ import annotations

import httpx
import numpy as np

from ..config import get_settings
from ..models import log
from ..textproc import normalize

_transport: httpx.AsyncBaseTransport | None = None
_remote_ok: bool | None = None  # نتيجة آخر محاولة للمزوّد البعيد خلال عمر العملية

# دمج موج: scikit-learn يُستورد عند الحاجة فقط (التجميع والذاكرة الدلالية). مسار «الفهم قبل التفاعل» في
# المحرك لا يحتاجه، وليس من متطلبات صورة الخادم — فلا يُسقط استيرادُه الدورة.
_HASHER = None


def l2_normalize(x):
    from sklearn.preprocessing import normalize
    return normalize(x)


def _hasher():
    global _HASHER
    if _HASHER is None:
        from sklearn.feature_extraction.text import HashingVectorizer
        _HASHER = HashingVectorizer(analyzer="char_wb", ngram_range=(2, 5), n_features=4096,
                                    alternate_sign=False, norm=None)
    return _HASHER


def set_transport(transport: httpx.AsyncBaseTransport | None) -> None:
    global _transport, _remote_ok
    _transport = transport
    _remote_ok = None


def _local(texts: list[str], fit_idf: bool) -> np.ndarray:
    """fit_idf=False: تجزئة حرفية ثابتة (للذاكرة). fit_idf=True: تحليل دلالي كامن LSA على كلمات المجموعة (للتجميع)."""
    if fit_idf and len(texts) >= 12:
        lsa = _lsa(texts)
        if lsa is not None:
            return lsa
    counts = _hasher().transform([normalize(t) for t in texts])
    if fit_idf and len(texts) >= 5:
        from sklearn.feature_extraction.text import TfidfTransformer
        counts = TfidfTransformer(sublinear_tf=True).fit_transform(counts)
    return l2_normalize(counts).toarray().astype(np.float32)


def _lsa(texts: list[str]) -> np.ndarray | None:
    """TF-IDF على الكلمات المطبّعة (بلا كلمات توقف) وثنائياتها ثم SVD: يقرّب المنشورات التي تشترك في المفردات."""
    from sklearn.decomposition import TruncatedSVD
    from sklearn.feature_extraction.text import TfidfVectorizer

    from ..textproc import tokens

    def analyzer(doc: str) -> list[str]:
        toks = tokens(doc)
        return toks + [f"{a}_{b}" for a, b in zip(toks, toks[1:])]

    try:
        tfidf = TfidfVectorizer(analyzer=analyzer, min_df=2, max_df=0.6, sublinear_tf=True).fit_transform(texts)
    except ValueError:
        return None
    if tfidf.shape[1] < 8:
        return None
    dims = min(48, tfidf.shape[1] - 1, len(texts) - 1)
    if dims < 4:
        return None
    reduced = TruncatedSVD(n_components=dims, random_state=42).fit_transform(tfidf)
    norms = np.linalg.norm(reduced, axis=1)
    if (norms == 0).mean() > 0.2:   # نصوص كثيرة بلا مفردات مشتركة: التجزئة الحرفية أنسب
        return None
    return l2_normalize(reduced).astype(np.float32)


async def _remote(texts: list[str]) -> np.ndarray | None:
    s = get_settings()
    provider = s.embed_provider
    if provider == "auto":
        provider = "openai" if s.llm_provider == "openai" else "ollama"
    base = s.embed_base_url or s.llm_base_url
    key = s.embed_api_key or s.llm_api_key
    out: list[list[float]] = []
    try:
        async with httpx.AsyncClient(timeout=120, transport=_transport) as client:
            for i in range(0, len(texts), 64):
                batch = [t[:2000] or " " for t in texts[i:i + 64]]
                if provider == "ollama":
                    r = await client.post(f"{base}/api/embed", json={"model": s.embed_model, "input": batch})
                    r.raise_for_status()
                    out.extend(r.json()["embeddings"])
                else:
                    r = await client.post(f"{base}/embeddings", json={"model": s.embed_model, "input": batch},
                                          headers={"Authorization": f"Bearer {key}"} if key else {})
                    r.raise_for_status()
                    data = sorted(r.json()["data"], key=lambda d: d.get("index", 0))
                    out.extend(d["embedding"] for d in data)
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        log.warning("embedding provider failed (%s); falling back to local: %s", provider, exc)
        return None
    arr = np.asarray(out, dtype=np.float32)
    if arr.ndim != 2 or arr.shape[0] != len(texts):
        return None
    return l2_normalize(arr)


async def embed(texts: list[str], *, fit_idf: bool = True) -> tuple[np.ndarray, str]:
    """يعيد (مصفوفة متجهات مطبّعة، اسم الخلفية المستخدمة)."""
    global _remote_ok
    s = get_settings()
    if not texts:
        return np.zeros((0, 1), dtype=np.float32), "none"
    if s.embed_provider != "local" and _remote_ok is not False:
        arr = await _remote(texts)
        _remote_ok = arr is not None
        if arr is not None:
            return arr, f"semantic:{s.embed_model}"
    return _local(texts, fit_idf), "local-lexical"


async def embed_stable(texts: list[str]) -> tuple[np.ndarray, str]:
    """تضمين ثابت بين الاستدعاءات (للذاكرة): لا يعتمد على إحصاءات المجموعة."""
    return await embed(texts, fit_idf=False)
