"""النموذج اللغوي: مزوّد قابل للتغيير من الإعدادات.

- openai: أي واجهة متوافقة مع OpenAI (OpenRouter، OpenAI، وغيرها) عبر /chat/completions
- ollama: نماذج محلية عبر /api/chat
- none: بلا نموذج؛ الأدوات تعمل بالتحليل الإحصائي وتذكر ذلك في مخرجاتها
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
from contextlib import contextmanager
from contextvars import ContextVar

import httpx

from .. import memory
from ..activity import track
from ..config import get_settings
from ..models import XIError, log

_JSON_BLOCK = re.compile(r"\{.*\}", re.S)
_THINK = re.compile(r"<think>.*?</think>", re.S)

_transport: httpx.AsyncBaseTransport | None = None  # يُحقن في الاختبارات

#: دمج موج: خلفية النموذج لهذا السياق (دورة موظف). ``backend.chat(prompt, system, images, want_json,
#: max_tokens, temperature) -> str`` متزامنة، و``backend.available``/``backend.vision`` منطقيتان.
#: بها تمر كل النداءات عبر بوابة موج (الميزانية، سجل الاستهلاك، حدود التزامن) لا عبر HTTP مباشر.
_backend: ContextVar = ContextVar("xi_llm_backend", default=None)


@contextmanager
def use_backend(backend):
    token = _backend.set(backend)
    try:
        yield backend
    finally:
        _backend.reset(token)


def set_transport(transport: httpx.AsyncBaseTransport | None) -> None:
    global _transport
    _transport = transport


def available() -> bool:
    backend = _backend.get()
    if backend is not None:
        return bool(backend.available)
    s = get_settings()
    if s.llm_provider == "none" or not s.llm_model:
        return False
    if s.llm_provider == "openai" and not s.llm_api_key and "127.0.0.1" not in s.llm_base_url \
            and "localhost" not in s.llm_base_url:
        return False
    return True


def vision_available() -> bool:
    backend = _backend.get()
    if backend is not None:
        return bool(backend.available and backend.vision)
    return available() and bool(get_settings().vision_model)


def vision_setup_message() -> str:
    settings = get_settings()
    if (settings.llm_provider == "openai"
            and settings.llm_base_url == "https://openrouter.ai/api/v1"
            and not settings.llm_api_key):
        return "تحليل الصور عبر OpenRouter يتطلب ضبط XI_LLM_API_KEY في ملف .env ثم إعادة تشغيل الخادم"
    if not settings.vision_model:
        return "لم يُضبط نموذج الرؤية"
    return "نموذج الرؤية غير متاح"


def describe() -> dict:
    s = get_settings()
    return {"provider": s.llm_provider, "model": s.llm_model, "vision_model": s.vision_model,
            "available": available(),
            "vision_status": None if vision_available() else vision_setup_message()}


def _data_uri(image: bytes, mime: str = "image/jpeg") -> str:
    return f"data:{mime};base64,{base64.b64encode(image).decode()}"


async def chat(prompt: str, system: str = "", *, images: list[bytes | str] | None = None, want_json: bool = False,
               max_tokens: int = 1200, temperature: float = 0.2, use_cache: bool = True) -> str:
    """يعيد نص الرد. يرفع XIError إذا تعذّر الاتصال أو لم يُضبط نموذج."""
    s = get_settings()
    backend = _backend.get()
    if backend is not None:
        return await _chat_backend(backend, prompt, system, images, want_json, max_tokens, temperature, use_cache)
    if not available():
        raise XIError("llm_unavailable", "لم يُضبط نموذج لغوي. اضبط XI_LLM_PROVIDER و XI_LLM_MODEL (و XI_LLM_API_KEY)")
    model = s.vision_model if images else s.llm_model
    if images and not model:
        raise XIError("vision_unavailable", "لم يُضبط نموذج رؤية (XI_VISION_MODEL)")
    key = None
    if use_cache and temperature <= 0.3:
        img_hash = [memory.cache_key(i) if isinstance(i, str) else hashlib.sha256(i).hexdigest() for i in images or []]
        key = memory.cache_key("llm", s.llm_provider, s.llm_base_url, model, system, prompt, img_hash, want_json, max_tokens)
        hit = memory.cache_get(key)
        if hit is not None:
            return hit
    direct_openrouter = s.llm_base_url == "https://openrouter.ai/api/v1"
    transport = _transport
    if transport is None and direct_openrouter:
        transport = httpx.AsyncHTTPTransport(trust_env=False, retries=1)
    with track("llm"):
        try:
            async with asyncio.timeout(s.llm_timeout), httpx.AsyncClient(
                    timeout=s.llm_timeout, transport=transport, trust_env=not direct_openrouter) as client:
                if s.llm_provider == "ollama":
                    text = await _ollama(client, s, model, prompt, system, images, want_json, max_tokens, temperature)
                elif s.llm_provider == "openai":
                    text = await _openai(client, s, model, prompt, system, images, want_json, max_tokens, temperature)
                else:
                    raise XIError("bad_config", f"مزوّد نموذج غير معروف: {s.llm_provider}")
        except (httpx.TimeoutException, TimeoutError) as exc:
            raise XIError("llm_timeout", "انتهت مهلة الاتصال بالنموذج اللغوي") from exc
        except (ValueError, TypeError, AttributeError) as exc:
            raise XIError("llm_invalid_response", "استجابة النموذج اللغوي غير صالحة") from exc
        except httpx.HTTPError as exc:
            raise XIError("llm_unreachable", f"تعذّر الاتصال بالنموذج اللغوي ({s.llm_provider})") from exc
        if not isinstance(text, str):
            raise XIError("llm_invalid_response", "محتوى استجابة النموذج اللغوي غير صالح")
    text = _THINK.sub("", text).strip()
    if key and text:
        memory.cache_set(key, text, s.llm_cache_ttl_seconds)
    return text


async def _chat_backend(backend, prompt, system, images, want_json, max_tokens, temperature, use_cache) -> str:
    """نداء عبر خلفية المستضيف (موج) مع ذاكرة النتائج نفسها: نفس المنشور ونفس المطالبة ⇒ لا نداء ثانٍ."""
    if not backend.available:
        raise XIError("llm_unavailable", "لا نموذج لغوي متاح في محرك موج")
    if images and not backend.vision:
        raise XIError("vision_unavailable", "نموذج الرؤية غير متاح في محرك موج")
    key = None
    if use_cache and temperature <= 0.3:
        img_hash = [memory.cache_key(i) if isinstance(i, str) else hashlib.sha256(i).hexdigest() for i in images or []]
        key = memory.cache_key("llm", "host", getattr(backend, "model", ""), bool(images), system, prompt,
                               img_hash, want_json, max_tokens)
        hit = memory.cache_get(key)
        if hit is not None:
            return hit
    with track("llm"):
        try:
            text = await asyncio.to_thread(backend.chat, prompt, system, images, want_json, max_tokens, temperature)
        except XIError:
            raise
        except Exception as exc:  # noqa: BLE001 - تُترجم لأخطاء الأداة الموحّدة؛ الميزانية تُعاد كما هي للمستضيف
            if getattr(backend, "passthrough", ()) and isinstance(exc, tuple(backend.passthrough)):
                raise
            raise XIError("llm_unreachable", f"تعذّر نداء النموذج عبر المستضيف: {type(exc).__name__}") from exc
    text = _THINK.sub("", text or "").strip()
    if key and text:
        memory.cache_set(key, text, get_settings().llm_cache_ttl_seconds)
    return text


async def _ollama(client, s, model, prompt, system, images, want_json, max_tokens, temperature) -> str:
    msg = {"role": "user", "content": prompt}
    if images:
        msg["images"] = [base64.b64encode(i).decode() for i in images if isinstance(i, bytes)]
    # بعض النماذج المحلية «تفكّر» قبل الإجابة حتى مع think=false، والتفكير يستهلك من حد الرموز؛
    # نضيف هامشاً له، وإن عاد الرد فارغاً نعيد المحاولة بهامش أكبر ودون قيد صيغة JSON.
    body = {"model": model, "stream": False, "think": False,
            "messages": ([{"role": "system", "content": system}] if system else []) + [msg],
            "options": {"temperature": temperature, "num_predict": max_tokens + 1500}}
    if images:
        body["options"]["num_ctx"] = 8192      # الصورة مع التفكير تتجاوز نافذة السياق الافتراضية فيعود الرد فارغاً
    if want_json:
        body["format"] = "json"

    async def send() -> dict:
        r = await client.post(f"{s.llm_base_url}/api/chat", json=body)
        if r.status_code == 400 and "think" in r.text:  # نموذج لا يدعم خيار التفكير
            body.pop("think", None)
            r = await client.post(f"{s.llm_base_url}/api/chat", json=body)
        if r.status_code >= 400:
            raise XIError("llm_error", f"خطأ من Ollama ({r.status_code})")
        return r.json().get("message") or {}

    message = await send()
    if not (message.get("content") or "").strip() and message.get("thinking"):
        body.pop("format", None)
        body["options"]["num_predict"] = max_tokens + 5000
        message = await send()
    return message.get("content", "") or ""


async def _openai(client, s, model, prompt, system, images, want_json, max_tokens, temperature) -> str:
    if images:
        content = [{"type": "text", "text": prompt}] + [
            {"type": "image_url", "image_url": {"url": i if isinstance(i, str) else _data_uri(i)}} for i in images]
    else:
        content = prompt
    body = {"model": model, "temperature": temperature, "max_tokens": max_tokens,
            "messages": ([{"role": "system", "content": system}] if system else [])
            + [{"role": "user", "content": content}]}
    if want_json:
        body["response_format"] = {"type": "json_object"}
    headers = {"Authorization": f"Bearer {s.llm_api_key}"} if s.llm_api_key else {}
    headers["X-Title"] = "X Intelligence MCP"
    url = f"{s.llm_base_url}/chat/completions"
    r = await client.post(url, json=body, headers=headers)
    # بعض النماذج ترفض response_format أو temperature؛ نعيد الطلب بدون المعامل المرفوض
    for param in ("response_format", "temperature"):
        if r.status_code in (400, 404, 422) and param in body and param.split("_")[0] in r.text.lower():
            body.pop(param)
            r = await client.post(url, json=body, headers=headers)
    if r.status_code in (401, 403):
        raise XIError("llm_auth", "مفتاح النموذج اللغوي غير صحيح أو غير مصرّح له بهذا النموذج")
    if r.status_code == 429:
        raise XIError("llm_rate_limited", "بلغ مزوّد النموذج حد الطلبات أو الرصيد")
    if r.status_code >= 400:
        raise XIError("llm_error", f"خطأ من مزوّد النموذج ({r.status_code})")
    data = r.json()
    if data.get("error"):
        raise XIError("llm_error", "أعاد مزوّد النموذج خطأ داخل الاستجابة")
    choices = data.get("choices") or []
    if not choices:
        return ""
    content = (choices[0].get("message") or {}).get("content") or ""
    if isinstance(content, list):
        content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return content


def parse_json(text: str) -> dict | None:
    if not text:
        return None
    t = text.strip()
    if t.startswith("```"):
        t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t, flags=re.S)
    for candidate in (t, (_JSON_BLOCK.search(t) or [None])[0] if _JSON_BLOCK.search(t) else None):
        if not candidate:
            continue
        try:
            obj = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


async def chat_json(prompt: str, system: str = "", *, images: list[bytes | str] | None = None,
                    max_tokens: int = 1500, raw_fallback: bool = False) -> dict | None:
    """يعيد قاموساً أو None إذا لم يتوفر نموذج أو فشل التحليل. لا يرفع استثناء: الأدوات تتراجع للتحليل الإحصائي."""
    if not available() or (images and not vision_available()):
        return None
    try:
        text = await chat(prompt, system, images=images, want_json=True, max_tokens=max_tokens)
    except XIError as exc:
        log.warning("LLM call failed: %s", exc.message)
        return None
    obj = parse_json(text)
    if obj is None:
        log.warning("LLM returned non-JSON output (%d chars)", len(text))
        # عند الطلب فقط: يُعاد النص الخام تحت _raw ليستخدمه المستدعي وصفاً حراً
        return {"_raw": text} if raw_fallback and text.strip() else None
    return obj


RULES = (
    "أنت محلل محتوى دقيق. التزم بما في النصوص المعطاة فقط ولا تختلق معلومات أو منشورات. "
    "افصل بين ما هو معلن وما هو استنتاج، واذكر عدم اليقين صراحة. "
    "لا تستنتج هوية أو جنسية أو انتماء أو ولاء أي شخص. "
    "أجب بالعربية الفصحى الواضحة وبصيغة JSON فقط دون أي نص خارجها."
)
