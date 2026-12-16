"""اختيار مزوّد البيانات حسب الإعدادات.

دمج موج: المزوّد الافتراضي ``aeos`` يحقنه محرك موج لكل دورة عبر ``use_provider`` (ContextVar)، فلا يتشارك
عمّال متزامنون مزوّداً واحداً ولا تتسرّب بيانات موظف إلى آخر. أُزيل مزوّد ``legacy`` (جلب X بملف كوكيز
مستقل): كان يفتح جلسة X خارج جلسة الموظف وقيود ملكيته وتدوير عناوينه.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

from ..config import get_settings
from ..models import XIError
from .base import DataProvider

_provider: DataProvider | None = None
_scoped: ContextVar[DataProvider | None] = ContextVar("xi_scoped_provider", default=None)


@contextmanager
def use_provider(provider: DataProvider):
    """مزوّد لهذا السياق فقط (دورة موظف واحدة)."""
    token = _scoped.set(provider)
    try:
        yield provider
    finally:
        _scoped.reset(token)


def get_provider() -> DataProvider:
    global _provider
    scoped = _scoped.get()
    if scoped is not None:
        scoped.notes = []
        return scoped
    if _provider is None:
        kind = get_settings().effective_data_provider
        if kind == "x_api":
            from .x_api import XApiProvider
            _provider = XApiProvider()
        elif kind == "file":
            from .file_provider import FileProvider
            _provider = FileProvider()
        elif kind == "aeos":
            raise XIError("bad_config", "مزوّد موج يُحقن لكل دورة (use_provider) — لا مزوّد عام")
        else:
            raise XIError("bad_config", f"مزوّد بيانات غير معروف: {kind}")
    _provider.notes = []
    return _provider


def set_provider(provider: DataProvider | None) -> None:
    """للاختبارات أو لحقن مزوّد مرخّص آخر."""
    global _provider
    _provider = provider
