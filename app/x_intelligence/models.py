"""نماذج البيانات الموحّدة ومغلّف المخرجات."""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from pydantic import BaseModel, Field

log = logging.getLogger("xi")


class XIError(Exception):
    """خطأ متوقع يُعاد للمستخدم بصيغة موحّدة."""

    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


class Media(BaseModel):
    type: str = "photo"                 # photo | video | animated_gif
    url: str = ""                       # رابط الصورة أو ملف الفيديو
    preview_url: str = ""
    duration_ms: int | None = None
    alt_text: str = ""


class Post(BaseModel):
    id: str
    text: str = ""
    author_username: str = ""
    author_name: str = ""
    author_id: str = ""
    created_at: datetime | None = None
    lang: str = ""
    kind: str = "original"              # original | reply | repost | quote
    likes: int = 0
    reposts: int = 0
    replies: int = 0
    quotes: int = 0
    views: int | None = None
    hashtags: list[str] = Field(default_factory=list)
    urls: list[str] = Field(default_factory=list)
    mentions: list[str] = Field(default_factory=list)
    media: list[Media] = Field(default_factory=list)
    conversation_id: str = ""
    in_reply_to_id: str = ""
    referenced_id: str = ""             # المنشور المعاد نشره أو المقتبس
    referenced_text: str = ""
    referenced_author: str = ""

    @property
    def url(self) -> str:
        if self.author_username:
            return f"https://x.com/{self.author_username}/status/{self.id}"
        return f"https://x.com/i/status/{self.id}"

    @property
    def engagement(self) -> int:
        return self.likes + self.reposts + self.replies + self.quotes

    def public(self, reason: str = "", topic: str = "") -> dict:
        """تمثيل المنشور في المخرجات مع رابطه الأصلي."""
        d = {
            "id": self.id,
            "text": self.text,
            "author": f"@{self.author_username}" if self.author_username else "",
            "author_name": self.author_name,
            "url": self.url,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "kind": self.kind,
            "likes": self.likes,
            "reposts": self.reposts,
            "replies": self.replies,
            "quotes": self.quotes,
            "views": self.views,
            "has_media": bool(self.media),
        }
        if topic:
            d["topic"] = topic
        if reason:
            d["selection_reason"] = reason
        return d


class User(BaseModel):
    id: str = ""
    username: str
    name: str = ""
    bio: str = ""
    declared_location: str = ""
    created_at: datetime | None = None
    followers: int | None = None
    following: int | None = None
    posts_count: int | None = None
    verified: bool | None = None
    verified_type: str = ""
    urls: list[str] = Field(default_factory=list)

    @property
    def profile_url(self) -> str:
        return f"https://x.com/{self.username}"


# ---------------------------------------------------------------- الوقت

_REL = re.compile(r"^\s*(\d+)\s*([hdwm])\s*$", re.I)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def parse_time(value: str | None, *, ref: datetime | None = None) -> datetime | None:
    """يقبل ISO-8601 أو مدة نسبية مثل 24h / 7d / 2w / 1m (قبل الآن)."""
    if not value:
        return None
    value = str(value).strip()
    if value in {"الآن", "الان"} or value.lower() == "now":
        return ref or now_utc()
    if len(value) <= 3 and value.isdecimal() and int(value) > 0:
        value += "d"
    try:
        m = _REL.fullmatch(value)
        if m:
            n = int(m.group(1))
            hours_per_unit = {"h": 1, "d": 24, "w": 168, "m": 720}
            return (ref or now_utc()) - timedelta(hours=n * hours_per_unit[m.group(2).lower()])
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, OverflowError) as exc:
        raise XIError("invalid_time", "صيغة الوقت غير صحيحة. استخدم ISO-8601 أو مدة مثل 7d") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def resolve_range(since: str | None, until: str | None, default_days: int = 7) -> tuple[datetime, datetime]:
    end = parse_time(until) or now_utc()
    start = parse_time(since, ref=end) or (end - timedelta(days=default_days))
    if start >= end:
        raise XIError("invalid_range", "بداية الفترة يجب أن تسبق نهايتها")
    return start, end


# ---------------------------------------------------------------- المغلّف

def envelope(tool: str, data: dict, *, sample: dict | None = None, confidence: dict | None = None,
             limitations: list[str] | None = None, warnings: list[str] | None = None) -> dict[str, Any]:
    """مخرجات موحّدة لكل الأدوات: البيانات، العينة، الثقة، الحدود."""
    out: dict[str, Any] = {
        "ok": True,
        "tool": tool,
        "generated_at": now_utc().isoformat(),
        "data": data,
    }
    if sample is not None:
        out["sample"] = sample
    if confidence is not None:
        out["confidence"] = confidence
    out["limitations"] = limitations or []
    if warnings:
        out["warnings"] = warnings
    return out


def error_envelope(tool: str, code: str, message: str, details: dict | None = None) -> dict[str, Any]:
    return {
        "ok": False,
        "tool": tool,
        "generated_at": now_utc().isoformat(),
        "error": {"code": code, "message": message, "details": details or {}},
    }


def sample_info(posts: list[Post], *, requested: int, start: datetime | None, end: datetime | None,
                provider: str, extra: dict | None = None) -> dict:
    times = [p.created_at for p in posts if p.created_at]
    info = {
        "provider": provider,
        "requested": requested,
        "collected": len(posts),
        "period_requested": {"from": start.isoformat() if start else None, "to": end.isoformat() if end else None},
        "period_covered": {
            "from": min(times).isoformat() if times else None,
            "to": max(times).isoformat() if times else None,
        },
        "unique_authors": len({p.author_username for p in posts if p.author_username}),
    }
    if extra:
        info.update(extra)
    return info
