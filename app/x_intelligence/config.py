"""الإعدادات: تُقرأ من متغيرات البيئة أو من ملف .env بجانب المشروع.

كل مزوّد (بيانات، نموذج لغوي، تضمين، تفريغ صوت، بحث) قابل للتغيير من هنا دون تعديل الكود.
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel

# دمج موج (2026-12-16): الحزمة داخل app/x_intelligence. الجذر = جذر المستودع، والبيانات (ذاكرة التحليل
# وذاكرة نداءات النموذج المؤقتة والوسائط) تحت data/x_intelligence/ — خارج git ومع حجم moj_data في دوكر.
# لا .env مستقل: الإعدادات من بيئة موج، والنموذج اللغوي يمر عبر بوابة موج (app/aeos/employee/interaction_intel.py).
ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data" / "x_intelligence"


def _env(name: str, default: str = "") -> str:
    return os.environ.get(f"XI_{name}", default).strip()


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


class Settings(BaseModel):
    # --- مصدر البيانات ---
    data_provider: str = "aeos"            # aeos (يحقنه محرك موج لكل دورة) | x_api | file
    x_bearer_token: str = ""
    x_api_base: str = "https://api.x.com/2"
    x_search_scope: str = "recent"       # recent (آخر 7 أيام) | all (يتطلب صلاحية الأرشيف الكامل)
    x_max_rate_wait: int = 60            # أقصى انتظار بالثواني عند حد الطلبات قبل إرجاع خطأ
    file_data_dir: Path = DATA / "import"

    # --- النموذج اللغوي ---
    llm_provider: str = "aeos"           # aeos (بوابة موج) | ollama | openai | none
    llm_base_url: str = "https://openrouter.ai/api/v1"
    llm_api_key: str = ""
    llm_model: str = ""
    vision_model: str = ""
    llm_timeout: int = 180

    # --- التضمين الدلالي ---
    embed_provider: str = "local"        # auto | ollama | openai | local
    embed_base_url: str = ""             # فارغ = نفس عنوان النموذج اللغوي
    embed_api_key: str = ""
    embed_model: str = "bge-m3"

    # --- تفريغ الصوت ---
    stt_provider: str = "none"           # auto | faster_whisper | openai | none
    stt_model: str = "small"
    stt_base_url: str = ""
    stt_api_key: str = ""

    # --- البحث للتحقق من الادعاءات ---
    search_provider: str = "none"        # none | brave | tavily | searxng
    search_api_key: str = ""
    search_base_url: str = ""

    # --- التخزين والاحتفاظ ---
    db_path: Path = DATA / "xi.db"
    media_dir: Path = DATA / "media"
    cache_ttl_seconds: int = 900
    llm_cache_ttl_seconds: int = 7 * 24 * 3600
    retention_days: int = 180            # تحليلات الهاشتاقات والمنشورات والسرديات
    account_retention_days: int = 30     # تحليلات الحسابات تُحذف أسرع
    max_media_mb: int = 200

    # --- موضوع التركيز الافتراضي في تحليل الحسابات ---
    focus_keywords: list[str] = [
        "السعودية", "السعوديه", "المملكة", "المملكه", "الرياض", "سعودي", "سعوديه",
        "saudi", "ksa", "riyadh",
    ]

    log_level: str = "INFO"

    @property
    def effective_data_provider(self) -> str:
        if self.data_provider != "auto":
            return self.data_provider
        return "x_api" if self.x_bearer_token else "file"



@lru_cache(maxsize=1)
def get_settings() -> Settings:
    s = Settings(
        data_provider=_env("DATA_PROVIDER", "aeos"),
        x_bearer_token=_env("X_BEARER_TOKEN"),
        x_api_base=_env("X_API_BASE", "https://api.x.com/2").rstrip("/"),
        x_search_scope=_env("X_SEARCH_SCOPE", "recent"),
        x_max_rate_wait=_env_int("X_MAX_RATE_WAIT", 60),
        file_data_dir=Path(_env("FILE_DATA_DIR", str(DATA / "import"))),
        llm_provider=_env("LLM_PROVIDER", "aeos"),
        llm_base_url=_env("LLM_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/"),
        llm_api_key=_env("LLM_API_KEY"),
        llm_cache_ttl_seconds=_env_int("LLM_CACHE_TTL", 7 * 24 * 3600),
        llm_model=_env("LLM_MODEL", ""),
        vision_model=_env("VISION_MODEL", ""),
        llm_timeout=_env_int("LLM_TIMEOUT", 180),
        embed_provider=_env("EMBED_PROVIDER", "local"),   # لا نداء تضمين خارجي خارج بوابة موج
        embed_base_url=_env("EMBED_BASE_URL").rstrip("/"),
        embed_api_key=_env("EMBED_API_KEY"),
        embed_model=_env("EMBED_MODEL", "bge-m3"),
        stt_provider=_env("STT_PROVIDER", "none"),
        stt_model=_env("STT_MODEL", "small"),
        stt_base_url=_env("STT_BASE_URL").rstrip("/"),
        stt_api_key=_env("STT_API_KEY"),
        search_provider=_env("SEARCH_PROVIDER", "none"),
        search_api_key=_env("SEARCH_API_KEY"),
        search_base_url=_env("SEARCH_BASE_URL").rstrip("/"),
        db_path=Path(_env("DB_PATH", str(DATA / "xi.db"))),
        media_dir=Path(_env("MEDIA_DIR", str(DATA / "media"))),
        cache_ttl_seconds=_env_int("CACHE_TTL", 900),
        retention_days=_env_int("RETENTION_DAYS", 180),
        account_retention_days=_env_int("ACCOUNT_RETENTION_DAYS", 30),
        max_media_mb=_env_int("MAX_MEDIA_MB", 200),
        log_level=_env("LOG_LEVEL", "INFO"),
    )
    kw = _env("FOCUS_KEYWORDS")
    if kw:
        s.focus_keywords = [k.strip() for k in kw.split(",") if k.strip()]
    s.db_path.parent.mkdir(parents=True, exist_ok=True)
    s.media_dir.mkdir(parents=True, exist_ok=True)
    s.file_data_dir.mkdir(parents=True, exist_ok=True)
    return s


def reset_settings() -> None:
    """للاختبارات: إعادة قراءة الإعدادات بعد تغيير متغيرات البيئة."""
    get_settings.cache_clear()
