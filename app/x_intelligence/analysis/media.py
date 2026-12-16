"""تحليل الصور والفيديو: وصف بصري، استخراج النصوص، تفريغ الكلام، ملخص زمني."""
from __future__ import annotations

import asyncio
import hashlib
import io
import ipaddress
import json
import re
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlparse

import httpx

from .. import memory
from ..activity import track
from ..ai import llm
from ..config import ROOT, get_settings
from ..models import XIError, envelope, log

_transport: httpx.AsyncBaseTransport | None = None

NO_ID_RULE = ("لا تحدد هوية أي شخص حقيقي من ملامحه ولا تخمّن اسمه؛ صف المظهر العام فقط. "
              "لا تذكر تفاصيل غير ظاهرة فعلاً. إذا لم تكن متأكداً فقل ذلك.")


def set_transport(transport) -> None:
    global _transport
    _transport = transport


# ------------------------------------------------------------------ جلب الوسائط


def _allowed_local(path: Path) -> bool:
    s = get_settings()
    roots = [s.media_dir.resolve(), s.file_data_dir.resolve(), (ROOT / "data").resolve()]
    try:
        rp = path.resolve()
    except OSError:
        return False
    return any(rp == r or r in rp.parents for r in roots)


def _check_public_host(url: str) -> list[str]:
    """منع جلب عناوين داخلية (SSRF)."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise XIError("invalid_media", "رابط الوسائط يجب أن يكون http أو https")
    try:
        infos = socket.getaddrinfo(parsed.hostname, None, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise XIError("media_unreachable", f"تعذّر الوصول إلى نطاق الوسائط: {parsed.hostname}") from exc
    addresses = list(dict.fromkeys(info[4][0] for info in infos))
    for address in addresses:
        ip = ipaddress.ip_address(address)
        if not ip.is_global or ip.is_multicast:
            raise XIError("invalid_media", "رابط الوسائط يشير إلى عنوان داخلي غير مسموح")
    if not addresses:
        raise XIError("media_unreachable", "تعذر تحديد عنوان نطاق الوسائط")
    return addresses


class PublicMediaTransport(httpx.AsyncHTTPTransport):
    """Connect to an already validated IP while retaining the HTTP and TLS hostnames."""

    def __init__(self):
        super().__init__(trust_env=False, limits=httpx.Limits(max_keepalive_connections=0))

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        addresses = await asyncio.to_thread(_check_public_host, str(request.url))
        for index, address in enumerate(addresses):
            resolved = httpx.Request(
                request.method, request.url.copy_with(host=address),
                headers=request.headers, stream=request.stream,
                extensions={**request.extensions, "sni_hostname": request.url.raw_host.decode("ascii")},
            )
            try:
                return await super().handle_async_request(resolved)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if index == len(addresses) - 1:
                    raise
        raise XIError("media_unreachable", "تعذّر الاتصال بنطاق الوسائط")


async def fetch_media(source: str, max_mb: int | None = None) -> tuple[bytes, str]:
    """يعيد (البيانات، نوع المحتوى). المصدر: رابط عام أو ملف محلي داخل مجلد بيانات المشروع."""
    limit = (max_mb or get_settings().max_media_mb) * 1024 * 1024
    if not source:
        raise XIError("invalid_media", "مصدر الوسائط مطلوب")
    if not source.lower().startswith(("http://", "https://")):
        path = Path(source)
        if not path.is_file() or not _allowed_local(path):
            raise XIError("invalid_media", "الملف المحلي غير موجود أو خارج مجلد بيانات المشروع")
        if path.stat().st_size > limit:
            raise XIError("media_too_large", "حجم الملف يتجاوز الحد المسموح")
        ext = path.suffix.lower()
        ctype = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
                 ".gif": "image/gif", ".mp4": "video/mp4", ".mov": "video/quicktime"}.get(ext, "")
        return path.read_bytes(), ctype
    try:
        async with asyncio.timeout(65), httpx.AsyncClient(
                timeout=15, follow_redirects=True, max_redirects=4,
                trust_env=False, transport=_transport or PublicMediaTransport()) as client:
            async with client.stream("GET", source) as r:
                if r.status_code >= 400:
                    raise XIError("media_unreachable", f"تعذّر تنزيل الوسائط ({r.status_code})")
                chunks, size = [], 0
                async for chunk in r.aiter_bytes():
                    size += len(chunk)
                    if size > limit:
                        raise XIError("media_too_large", "حجم الوسائط يتجاوز الحد المسموح")
                    chunks.append(chunk)
                return b"".join(chunks), r.headers.get("content-type", "").split(";")[0]
    except (httpx.HTTPError, TimeoutError) as exc:
        raise XIError("media_unreachable", "تعذّر تنزيل الوسائط أو انتهت المهلة") from exc


# ------------------------------------------------------------------ الصور


def _image_meta(data: bytes) -> tuple[dict, bytes]:
    """بيانات الصورة وتحويلها إلى JPEG بحجم مناسب للنموذج."""
    from PIL import Image
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception as exc:
        raise XIError("invalid_media", "الملف ليس صورة صالحة") from exc
    meta = {"format": img.format, "width": img.width, "height": img.height,
            "sha256": hashlib.sha256(data).hexdigest()[:16]}
    software = ""
    try:
        exif = img.getexif()
        software = str(exif.get(0x0131, "") or "")
    except Exception:
        pass
    if software:
        meta["exif_software"] = software
    rgb = img.convert("RGB")
    rgb.thumbnail((1568, 1568))
    buf = io.BytesIO()
    rgb.save(buf, format="JPEG", quality=88)
    return meta, buf.getvalue()


def _ocr_local(jpeg: bytes) -> str | None:
    """OCR محلي اختياري عبر Tesseract إن كان مثبتاً. يعيد None إذا لم يتوفر."""
    if not shutil.which("tesseract"):
        return None
    try:
        import pytesseract
        from PIL import Image
        return pytesseract.image_to_string(Image.open(io.BytesIO(jpeg)), lang="ara+eng").strip()
    except Exception:
        return None


async def describe_image(data: bytes, post_text: str = "") -> dict:
    """تحليل صورة واحدة. يعيد قاموس التحليل؛ الحقل vision_used يبيّن إن استُخدم نموذج رؤية."""
    meta, jpeg = _image_meta(data)
    result: dict = {"metadata": meta, "vision_used": False}
    ocr = _ocr_local(jpeg)
    if ocr is not None:
        result["ocr_text_local"] = ocr
    edit_hints = []
    if meta.get("exif_software"):
        edit_hints.append(f"بيانات الصورة تذكر برنامج «{meta['exif_software']}»؛ هذا لا يثبت تعديل المحتوى")
    if not llm.vision_available():
        result["status"] = llm.vision_setup_message() + "؛ المتوفر بيانات الصورة فقط"
        result["edit_signs"] = {"observations": edit_hints, "conclusive": False}
        return result
    ctx = f"نص المنشور المرافق للصورة:\n«{post_text[:600]}»\n\n" if post_text else "لا يوجد نص مرافق.\n\n"
    obj = await llm.chat_json(
        ctx + "حلل الصورة المرفقة وأعد JSON بالشكل:\n"
        '{"description": "وصف العناصر الظاهرة", "ocr_text": "كل النصوص الظاهرة في الصورة كما هي (عربي وإنجليزي)", '
        '"image_type": "صورة فوتوغرافية|لقطة شاشة|رسم بياني|جدول|تصميم|ميم|وثيقة|أخرى", '
        '"charts_tables": "قراءة الأرقام والمحاور إن وُجد رسم بياني أو جدول، وإلا نص فارغ", '
        '"logos_symbols": ["شعارات أو رموز ظاهرة"], '
        '"claims_in_image": ["ادعاءات مكتوبة داخل الصورة قابلة للتحقق"], '
        '"relation_to_text": "كيف ترتبط الصورة بنص المنشور", '
        '"text_image_contradiction": {"found": false, "detail": ""}, '
        '"visible_edit_signs": ["علامات تعديل ظاهرة إن وُجدت"], '
        '"uncertainties": ["ما لم يتضح"]}\n' + NO_ID_RULE,
        llm.RULES, images=[jpeg], max_tokens=1400)
    if not obj:
        result["status"] = "تعذّر تحليل الصورة بنموذج الرؤية"
        result["edit_signs"] = {"observations": edit_hints, "conclusive": False}
        return result
    result.update({
        "vision_used": True,
        "description": obj.get("description", ""),
        "ocr_text": obj.get("ocr_text", ""),
        "image_type": obj.get("image_type", ""),
        "charts_tables": obj.get("charts_tables", ""),
        "logos_symbols": obj.get("logos_symbols", []),
        "claims_in_image": obj.get("claims_in_image", []),
        "relation_to_text": obj.get("relation_to_text", ""),
        "text_image_contradiction": obj.get("text_image_contradiction", {"found": False, "detail": ""}),
        "edit_signs": {
            "observations": list(obj.get("visible_edit_signs", []) or []) + edit_hints,
            "conclusive": False,
            "note": "ملاحظات بصرية فقط؛ لا يمكن الجزم بالتلاعب من المظهر وحده",
        },
        "uncertainties": obj.get("uncertainties", []),
    })
    return result


async def describe_image_url(url: str, post_text: str = "") -> dict:
    """Send public X CDN image URL directly to OpenRouter; fall back to local download.

    Only X image CDN URLs are forwarded to the external model; other sources
    retain the previous download/validate/resize behavior.
    """
    parsed = urlparse(url)
    direct = (parsed.scheme == "https" and parsed.hostname == "pbs.twimg.com"
              and get_settings().llm_provider in ("openai", "aeos") and llm.vision_available())
    if direct:
        await asyncio.to_thread(_check_public_host, url)
        ctx = f"نص المنشور: {post_text[:600]}\n" if post_text else ""
        prompt = (ctx + "حلل الصورة وأعد JSON يتضمن description و ocr_text و image_type و "
                  "charts_tables و logos_symbols و claims_in_image و relation_to_text و "
                  "text_image_contradiction و visible_edit_signs و uncertainties. " + NO_ID_RULE)
        obj = await llm.chat_json(prompt, llm.RULES, images=[url], max_tokens=1400)
        if obj and (obj.get("description") or obj.get("ocr_text")):
            return {"metadata": {"source_url": url}, "vision_used": True,
                    "delivery_method": "direct_url", "description": obj.get("description", ""),
                    "ocr_text": obj.get("ocr_text", ""), "image_type": obj.get("image_type", ""),
                    "charts_tables": obj.get("charts_tables", ""),
                    "logos_symbols": obj.get("logos_symbols", []),
                    "claims_in_image": obj.get("claims_in_image", []),
                    "relation_to_text": obj.get("relation_to_text", ""),
                    "text_image_contradiction": obj.get("text_image_contradiction", {"found": False, "detail": ""}),
                    "edit_signs": {"observations": obj.get("visible_edit_signs", []), "conclusive": False},
                    "uncertainties": obj.get("uncertainties", [])}
        log.warning("Direct image URL analysis failed; downloading and retrying: %s", parsed.hostname)
    data, _ = await fetch_media(url, max_mb=25)
    result = await describe_image(data, post_text)
    result["delivery_method"] = "download_fallback" if direct else "download"
    return result


async def _media_post(source: str):
    from .post import post_id_from
    from ..providers import get_provider

    parsed = urlparse(source)
    if source.isascii() and source.isdigit():
        return await get_provider().get_post(source)
    if (parsed.scheme in {"http", "https"}
            and parsed.hostname in {"x.com", "www.x.com", "twitter.com", "www.twitter.com", "mobile.twitter.com"}
            and ("/status/" in parsed.path or "/statuses/" in parsed.path)):
        return await get_provider().get_post(post_id_from(parsed.path))
    return None


async def analyze_post_image(image: str, post_text: str = "", save: bool = True) -> dict:
    image = image.strip()
    post = await _media_post(image)
    image_url = image
    photos = []
    if post:
        photos = [item.url for item in post.media if item.type == "photo" and item.url]
        if not photos:
            raise XIError("post_has_no_image", "لا توجد صورة مرفقة بهذا المنشور. إذا كان يحتوي على فيديو فاستخدم أداة تحليل الفيديو.")
        image_url = photos[0]
        post_text = post_text or post.text
    result = (await describe_image_url(image_url, post_text) if image_url.lower().startswith(("http://", "https://"))
              else await describe_image((await fetch_media(image_url, max_mb=25))[0], post_text))
    if post:
        result.update(post_url=post.url, image_url=image_url, attached_image_count=len(photos))
    limitations = ["لا تُستنتج هوية الأشخاص من صورهم",
                   "اكتشاف التعديل ملاحظات بصرية غير قاطعة"]
    if len(photos) > 1:
        limitations.append("حُلّلت الصورة الأولى من الصور المرفقة بالمنشور")
    if not result["vision_used"]:
        limitations.append("لم يُستخدم نموذج رؤية؛ لا وصف ولا استخراج نصوص من الصورة")
    out = envelope("analyze_post_image", {"source": image, **result},
                   confidence={"score": 0.7 if result["vision_used"] else 0.1,
                               "method": "ثابتة بحسب توفر نموذج الرؤية؛ وصف النموذج قد يخطئ في التفاصيل الصغيرة"},
                   limitations=limitations)
    if save and result["vision_used"]:
        out["memory_id"] = await memory.save_analysis(
            "image", image, str(result.get("description", ""))[:400], result)
    return out


# ------------------------------------------------------------------ الفيديو

_VIDEO_FORMATS = "mov,matroska,webm,avi,mpeg,mpegts,flv,ogg,asf"

# دمج موج (2026-12-16): فك الفيديو بـ PyAV (مكتبات FFmpeg مضمّنة في حزمة av، وهي أصلاً من متطلبات
# faster-whisper) حين لا يوجد ffmpeg/ffprobe في الصورة. حدود قابلة للضبط: أقصى مدة تُحلَّل
# (XI_MAX_VIDEO_SECONDS) ومهلة التفريغ (XI_STT_TIMEOUT). نموذج التفريغ واحد لكل عملية ويُسلسَل.
import os  # noqa: E402
import threading  # noqa: E402

_WHISPER: dict = {}
_WHISPER_LOCK = threading.Lock()


def _max_video_seconds() -> float:
    try:
        return float(os.environ.get("XI_MAX_VIDEO_SECONDS", "180") or 180)
    except ValueError:
        return 180.0


def _stt_timeout() -> float:
    try:
        return float(os.environ.get("XI_STT_TIMEOUT", "150") or 150)
    except ValueError:
        return 150.0


def _have_av() -> bool:
    try:
        import av  # noqa: F401
        return True
    except ImportError:
        return False


def _av_probe(path: Path) -> dict:
    import av
    try:
        with av.open(str(path)) as c:
            v = next((s for s in c.streams if s.type == "video"), None)
            a = next((s for s in c.streams if s.type == "audio"), None)
            duration = float(c.duration / 1_000_000) if c.duration else (
                float(v.duration * v.time_base) if v is not None and v.duration else 0.0)
            fps = float(v.average_rate) if v is not None and v.average_rate else 0.0
            return {"duration_seconds": round(duration, 2), "width": v.width if v else None,
                    "height": v.height if v else None, "fps": round(fps, 2),
                    "video_codec": v.codec_context.name if v else None, "has_audio": a is not None,
                    "audio_codec": a.codec_context.name if a else None,
                    "size_mb": round(path.stat().st_size / 1048576, 2)}
    except av.error.FFmpegError as exc:  # type: ignore[attr-defined]
        raise XIError("invalid_media", "تعذّرت قراءة ملف الفيديو") from exc


def _av_frames(path: Path, duration: float, count: int, outdir: Path) -> list[tuple[float, bytes]]:
    import av
    frames = []
    with av.open(str(path)) as c:
        stream = next((s for s in c.streams if s.type == "video"), None)
        if stream is None:
            return []
        for i in range(count):
            t = duration * (i + 0.5) / count if duration > 0 else 0
            try:
                c.seek(int(t / float(stream.time_base)), stream=stream, any_frame=False, backward=True)
                frame = next((f for f in c.decode(stream) if f.time is None or f.time >= t - 0.05), None)
            except (av.error.FFmpegError, StopIteration):  # type: ignore[attr-defined]
                frame = None
            if frame is None:
                continue
            img = frame.to_image()
            img.thumbnail((960, 960))
            buf = io.BytesIO()
            img.convert("RGB").save(buf, format="JPEG", quality=80)
            frames.append((round(t, 2), buf.getvalue()))
    return frames


def _av_audio(path: Path, max_seconds: float):
    """المسار الصوتي 16kHz أحادي float32 (حتى max_seconds) — أو None بلا صوت."""
    import av
    import numpy as np
    with av.open(str(path)) as c:
        stream = next((s for s in c.streams if s.type == "audio"), None)
        if stream is None:
            return None
        res = av.AudioResampler(format="s16", layout="mono", rate=16000)
        chunks, total = [], 0
        for frame in c.decode(stream):
            for out in res.resample(frame):
                arr = out.to_ndarray().reshape(-1)
                chunks.append(arr)
                total += arr.size
            if total >= max_seconds * 16000:
                break
        if not chunks:
            return None
        return (np.concatenate(chunks)[: int(max_seconds * 16000)].astype(np.float32) / 32768.0)


def _whisper(model_name: str):
    from faster_whisper import WhisperModel  # type: ignore
    model = _WHISPER.get(model_name)
    if model is None:
        model = _WHISPER[model_name] = WhisperModel(model_name, device="cpu", compute_type="int8")
    return model


def _run(cmd: list[str], timeout: int = 300) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise XIError("media_timeout", "انتهت مهلة معالجة الفيديو") from exc


def _probe(path: Path) -> dict:
    if not shutil.which("ffprobe"):
        if _have_av():
            return _av_probe(path)
        raise XIError("ffmpeg_missing", "ffprobe غير مثبت؛ تحليل الفيديو يتطلب FFmpeg")
    r = _run(["ffprobe", "-protocol_whitelist", "file", "-format_whitelist", _VIDEO_FORMATS, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)])
    if r.returncode != 0:
        raise XIError("invalid_media", "تعذّرت قراءة ملف الفيديو")
    info = json.loads(r.stdout.decode("utf-8", "replace") or "{}")
    fmt = info.get("format", {})
    v = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), {})
    a = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), None)
    fps = 0.0
    if v.get("avg_frame_rate") and "/" in v["avg_frame_rate"]:
        num, den = v["avg_frame_rate"].split("/")
        fps = float(num) / float(den) if float(den or 0) else 0.0
    return {"duration_seconds": round(float(fmt.get("duration", 0) or 0), 2),
            "width": v.get("width"), "height": v.get("height"), "fps": round(fps, 2),
            "video_codec": v.get("codec_name"), "has_audio": a is not None,
            "audio_codec": a.get("codec_name") if a else None,
            "size_mb": round(int(fmt.get("size", 0) or 0) / 1048576, 2)}


def _frames(path: Path, duration: float, count: int, outdir: Path) -> list[tuple[float, bytes]]:
    """لقطات رئيسية موزعة زمنياً بالتساوي."""
    if not shutil.which("ffmpeg") and _have_av():
        return _av_frames(path, duration, count, outdir)
    frames = []
    for i in range(count):
        t = duration * (i + 0.5) / count if duration > 0 else 0
        out = outdir / f"f{i:02d}.jpg"
        r = _run(["ffmpeg", "-protocol_whitelist", "file", "-format_whitelist", _VIDEO_FORMATS, "-y", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", str(path), "-frames:v", "1",
                  "-vf", "scale='min(960,iw)':-2", "-q:v", "4", str(out)], timeout=120)
        if r.returncode == 0 and out.exists():
            frames.append((round(t, 2), out.read_bytes()))
    return frames


def _fmt_ts(sec: float) -> str:
    return f"{int(sec // 60):02d}:{int(sec % 60):02d}"


async def _transcribe(path: Path, workdir: Path) -> dict:
    """تفريغ الكلام. يعيد {available, segments, text, engine, note}."""
    s = get_settings()
    provider = s.stt_provider
    if provider == "none":
        return {"available": False, "segments": [], "text": "", "note": "تفريغ الصوت معطل في الإعدادات"}
    if not shutil.which("ffmpeg") and _have_av() and provider in ("auto", "faster_whisper"):
        return await _transcribe_av(path, s)
    wav = workdir / "audio.wav"
    r = await asyncio.to_thread(_run, ["ffmpeg", "-protocol_whitelist", "file", "-format_whitelist", _VIDEO_FORMATS, "-y", "-loglevel", "error", "-i", str(path), "-vn", "-ac", "1",
                                       "-ar", "16000", str(wav)], 25)
    if r.returncode != 0 or not wav.exists():
        return {"available": False, "note": "تعذّر استخراج المسار الصوتي", "segments": [], "text": ""}
    if provider in ("auto", "faster_whisper"):
        try:
            from faster_whisper import WhisperModel  # type: ignore
        except ImportError:
            if provider == "faster_whisper":
                return {"available": False, "segments": [], "text": "",
                        "note": "مكتبة faster-whisper غير مثبتة (pip install faster-whisper)"}
        else:
            def work():
                import wave

                import numpy as np
                # نقرأ ملف WAV (16kHz أحادي من FFmpeg) مباشرة ونمرره مصفوفةً، دون الاعتماد على مكتبة فك الصوت
                with wave.open(str(wav), "rb") as wf:
                    audio = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
                model = WhisperModel(s.stt_model, device="cpu", compute_type="int8")
                segs, info = model.transcribe(audio, language=None, vad_filter=True)
                return [{"start": round(x.start, 2), "end": round(x.end, 2), "text": x.text.strip()}
                        for x in segs], info.language

            try:
                segments, lang = await asyncio.wait_for(asyncio.to_thread(work), timeout=55)
                segments = [segment for segment in segments if segment["text"]]
                return {"available": bool(segments), "engine": f"faster-whisper:{s.stt_model}", "language": lang,
                        "segments": segments, "text": " ".join(x["text"] for x in segments),
                        "note": "" if segments else "لم يكتشف محرك التفريغ كلامًا واضحًا في المسار الصوتي"}
            except TimeoutError:
                return {"available": False, "segments": [], "text": "",
                        "note": "انتهت مهلة تفريغ الصوت بعد 55 ثانية"}
            except Exception as exc:
                log.warning("faster-whisper failed: %s", exc)
                if provider == "faster_whisper" or not s.stt_base_url:
                    return {"available": False, "segments": [], "text": "",
                            "note": f"فشل التفريغ المحلي (faster-whisper): {exc}"}
    if provider in ("auto", "openai") and s.stt_base_url:
        try:
            async with httpx.AsyncClient(timeout=300, transport=_transport) as client:
                resp = await client.post(
                    f"{s.stt_base_url}/audio/transcriptions",
                    headers={"Authorization": f"Bearer {s.stt_api_key or s.llm_api_key}"},
                    data={"model": s.stt_model, "response_format": "verbose_json"},
                    files={"file": ("audio.wav", wav.read_bytes(), "audio/wav")})
            if resp.status_code < 400:
                body = resp.json()
                segments = [{"start": round(x.get("start", 0), 2), "end": round(x.get("end", 0), 2),
                             "text": str(x.get("text", "")).strip()} for x in body.get("segments", []) or []]
                return {"available": True, "engine": f"api:{s.stt_model}", "language": body.get("language"),
                        "segments": segments, "text": body.get("text", "")}
            note = f"رفضت واجهة التفريغ الطلب ({resp.status_code})"
        except httpx.HTTPError as exc:
            note = f"تعذّر الاتصال بواجهة التفريغ: {exc}"
        return {"available": False, "segments": [], "text": "", "note": note}
    return {"available": False, "segments": [], "text": "",
            "note": "لم يُضبط محرك تفريغ صوت (faster-whisper محلياً أو واجهة متوافقة عبر XI_STT_BASE_URL)"}


async def _transcribe_av(path: Path, s) -> dict:
    """تفريغ عبر PyAV + faster-whisper (بلا ffmpeg CLI): مسار صوتي في الذاكرة، نموذج واحد مُسلسَل."""
    max_s = _max_video_seconds()
    audio = await asyncio.to_thread(_av_audio, path, max_s)
    if audio is None or not len(audio):
        return {"available": False, "segments": [], "text": "", "note": "الفيديو بلا مسار صوتي"}
    try:
        import faster_whisper  # noqa: F401
    except ImportError:
        return {"available": False, "segments": [], "text": "",
                "note": "مكتبة faster-whisper غير مثبتة (pip install faster-whisper)"}

    def work():
        with _WHISPER_LOCK:
            segs, info = _whisper(s.stt_model).transcribe(audio, language=None, vad_filter=True)
            return [{"start": round(x.start, 2), "end": round(x.end, 2), "text": x.text.strip()}
                    for x in segs], info.language

    try:
        segments, lang = await asyncio.wait_for(asyncio.to_thread(work), timeout=_stt_timeout())
    except TimeoutError:
        return {"available": False, "segments": [], "text": "",
                "note": f"انتهت مهلة تفريغ الصوت بعد {int(_stt_timeout())} ثانية"}
    except Exception as exc:  # noqa: BLE001
        log.warning("faster-whisper failed: %s", exc)
        return {"available": False, "segments": [], "text": "", "note": f"فشل التفريغ المحلي (faster-whisper): {exc}"}
    segments = [x for x in segments if x["text"]]
    note = "" if segments else "لم يكتشف محرك التفريغ كلامًا واضحًا في المسار الصوتي"
    if len(audio) >= max_s * 16000:
        note = (note + "؛ " if note else "") + f"فُرّغت أول {int(max_s)} ثانية فقط"
    return {"available": bool(segments), "engine": f"faster-whisper:{s.stt_model}", "language": lang,
            "segments": segments, "text": " ".join(x["text"] for x in segments), "note": note}


async def analyze_post_video(video: str, post_text: str = "", max_frames: int = 6, save: bool = True) -> dict:
    if not shutil.which("ffmpeg") and not _have_av():
        raise XIError("ffmpeg_missing", "FFmpeg غير مثبت؛ تحليل الفيديو يتطلبه")
    max_frames = max(2, min(12, max_frames))
    video = video.strip()
    post = await _media_post(video)
    video_url = video
    if post:
        video_url = next((item.url for item in post.media if item.type in {"video", "animated_gif"} and item.url), "")
        if not video_url:
            raise XIError("post_has_no_video", "لا يوجد فيديو قابل للتنزيل في هذا المنشور")
        post_text = post_text or post.text
    data, _ = await fetch_media(video_url)
    workdir = Path(tempfile.mkdtemp(prefix="xi_video_", dir=str(get_settings().media_dir)))
    try:
        src = workdir / "input.mp4"
        src.write_bytes(data)
        info = await asyncio.to_thread(_probe, src)
        duration = min(info["duration_seconds"], _max_video_seconds()) if info["duration_seconds"] else 0
        frames = await asyncio.to_thread(_frames, src, duration, max_frames, workdir)
        stt = {"available": False, "segments": [], "text": "", "note": "الفيديو بلا مسار صوتي"}
        if info["has_audio"]:
            with track("audio"):
                stt = await _transcribe(src, workdir)

    finally:
        shutil.rmtree(workdir, ignore_errors=True)   # لا تُحفظ الوسائط بعد التحليل

    scenes, vision_used = [], False
    if llm.vision_available():
        gate = asyncio.Semaphore(2)      # تحليل متوازٍ محدود: النماذج المحلية تتعثر مع طلبات كثيرة معاً

        async def one(t: float, jpeg: bytes) -> dict:
            async with gate:
                obj = await llm.chat_json(
                    f"هذه لقطة من فيديو عند الثانية {t}. أعد JSON: "
                    '{"scene": "وصف المشهد والحدث الظاهر", "on_screen_text": "النصوص الظاهرة كما هي"}\n' + NO_ID_RULE,
                    llm.RULES, images=[jpeg], max_tokens=500, raw_fallback=True)
            if obj and obj.get("_raw") and not obj.get("scene"):
                # رد غير منسّق (غالباً JSON مقطوع): نستخلص منه الوصف ونستخدمه كما هو
                raw = str(obj["_raw"]).strip()
                m = re.search(r'"scene"\s*:\s*"(.*)', raw, re.S)
                text = (m.group(1) if m else raw).split('", "on_screen_text"')[0]
                obj = {"scene": text.rstrip('"} \n')[:600]}
            ok = bool(obj and (obj.get("scene") or obj.get("on_screen_text")))
            return {"at": t, "timestamp": _fmt_ts(t), "scene": str((obj or {}).get("scene", "") or ""),
                    "on_screen_text": str((obj or {}).get("on_screen_text", "") or ""), "analyzed": ok}
        scenes = list(await asyncio.gather(*(one(t, f) for t, f in frames)))
        vision_used = any(s["analyzed"] for s in scenes)
    else:
        scenes = [{"at": t, "timestamp": _fmt_ts(t), "scene": "", "on_screen_text": "", "analyzed": False}
                  for t, _ in frames]

    # ربط الكلام بالمشهد المناسب زمنياً
    step = duration / max(1, len(scenes)) if duration else 0
    for i, sc in enumerate(scenes):
        lo, hi = i * step, (i + 1) * step
        sc["speech"] = " ".join(seg["text"] for seg in stt["segments"]
                                if seg["start"] < hi and seg["end"] > lo).strip()

    summary = None
    if llm.available() and (vision_used or stt["text"]):
        timeline_txt = "\n".join(
            f"[{sc['timestamp']}] "
            + (f"مشهد: {sc['scene']} | نص ظاهر: {sc['on_screen_text'] or 'لا يوجد'}" if sc["analyzed"]
               else "اللقطة لم تُحلَّل بصرياً (محتواها غير معروف، لا تفترضه)")
            + f" | كلام: {sc['speech'] or 'لا يوجد كلام مفرَّغ'}"
            for sc in scenes)
        summary = await llm.chat_json(
            (f"نص المنشور المرافق: «{post_text[:500]}»\n\n" if post_text else "")
            + f"خط زمني لفيديو مدته {duration} ثانية:\n{timeline_txt}\n\n"
            'أعد JSON: {"summary": "ملخص الفيديو", "key_moments": [{"timestamp": "mm:ss", "event": ""}], '
            '"claims": ["ادعاءات ومعلومات مهمة وردت في الكلام أو النص الظاهر"], '
            '"relation_to_post_text": "مدى توافق محتوى الفيديو مع نص المنشور", '
            '"uncertainties": ["نقاط عدم اليقين"]}\n'
            "اعتمد على الخط الزمني فقط. اللقطات عينة من الفيديو وليست كله.",
            llm.RULES, max_tokens=1200)

    uncertainties = list((summary or {}).get("uncertainties", []) or [])
    uncertainties.append(f"حُللت {len(frames)} لقطة موزعة زمنياً فقط؛ ما بينها لم يُشاهد")
    if not stt["available"]:
        uncertainties.append(f"لم يُفرَّغ الكلام: {stt.get('note', '')}")
    if not vision_used:
        uncertainties.append("لم تُحلَّل اللقطات بصرياً لعدم توفر نموذج رؤية")
    elif any(not sc["analyzed"] for sc in scenes):
        failed = [sc["timestamp"] for sc in scenes if not sc["analyzed"]]
        uncertainties.append(f"تعذّر تحليل اللقطات عند: {', '.join(failed)}")
    data_out = {
        "source": video, "video_info": info,
        **({"post_url": post.url, "video_url": video_url} if post else {}),
        "summary": (summary or {}).get("summary", ""),
        "transcript": {"available": stt["available"], "engine": stt.get("engine"),
                       "language": stt.get("language"), "text": stt["text"], "segments": stt["segments"],
                       "note": stt.get("note", "")},
        "scenes": scenes,
        "key_moments": (summary or {}).get("key_moments", []),
        "claims": (summary or {}).get("claims", []),
        "relation_to_post_text": (summary or {}).get("relation_to_post_text", ""),
        "uncertainties": uncertainties,
        "vision_used": vision_used,
    }
    score = 0.15 + (0.4 if vision_used else 0) + (0.35 if stt["available"] else 0)
    out = envelope("analyze_post_video", data_out,
                   confidence={"score": round(score, 2),
                               "method": "0.15 أساس + 0.40 إن حُللت اللقطات بصرياً + 0.35 إن فُرّغ الكلام"},
                   limitations=["التحليل على عينة لقطات وليس كل إطار", "لا تُستنتج هوية الأشخاص الظاهرين",
                                "دقة تفريغ اللهجات تعتمد على محرك التفريغ المستخدم"])
    if save and (vision_used or stt["available"]):
        out["memory_id"] = await memory.save_analysis("video", video, data_out["summary"][:400] or "تحليل فيديو", {
            k: data_out[k] for k in ("video_info", "summary", "key_moments", "claims", "uncertainties")})
    return out
