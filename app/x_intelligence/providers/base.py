"""واجهة مزوّد البيانات. كل مصدر (X API الرسمي، ملفات، مزوّد مرخّص آخر) ينفّذ هذه الواجهة."""
from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime

from ..models import Post, User


class DataProvider(ABC):
    name: str = "base"
    #: ملاحظات عن حدود المصدر تُضاف إلى مخرجات الأدوات
    notes: list[str]

    def __init__(self) -> None:
        self.notes = []

    @abstractmethod
    async def get_user(self, username: str) -> User: ...

    @abstractmethod
    async def get_user_posts(self, username: str, limit: int, start: datetime | None, end: datetime | None,
                             kinds: set[str]) -> list[Post]: ...

    @abstractmethod
    async def search_posts(self, query: str, limit: int, start: datetime, end: datetime,
                           buckets: int = 8) -> list[Post]:
        """بحث موزّع زمنياً: تُقسَّم الفترة إلى شرائح ويُجلب من كل شريحة نصيب متساوٍ."""

    @abstractmethod
    async def get_post(self, post_id: str) -> Post: ...

    @abstractmethod
    async def get_conversation(self, post: Post, limit: int = 50) -> list[Post]: ...

    @abstractmethod
    async def get_quotes(self, post_id: str, limit: int = 20) -> list[Post]: ...

    async def aclose(self) -> None:  # pragma: no cover - اختياري
        return None
