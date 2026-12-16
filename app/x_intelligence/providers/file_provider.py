"""مزوّد الملفات: يقرأ بيانات صدّرتها أنت (JSON / JSONL / CSV) من مجلد الاستيراد.

يقبل أسماء حقول شائعة متعددة لكل خانة، فلا يشترط صيغة واحدة.
ملف اختياري باسم users.json (قائمة أو قاموس) لبيانات الحسابات المعلنة.
"""
from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

from ..config import get_settings
from ..models import Media, Post, User, XIError, log
from ..textproc import extract_hashtags, extract_mentions, extract_urls, normalize, query_terms
from .base import DataProvider

_ALIASES = {
    "id": ["id", "tweet_id", "post_id", "id_str", "رقم التغريدة"],
    "text": ["text", "full_text", "content", "tweet", "النص", "نص التغريدة"],
    "author_username": ["author_username", "username", "screen_name", "user", "author", "اليوزر", "الحساب"],
    "author_name": ["author_name", "name", "display_name", "الاسم"],
    "author_id": ["author_id", "user_id"],
    "created_at": ["created_at", "date", "time", "timestamp", "التاريخ", "وقت النشر"],
    "lang": ["lang", "language"],
    "kind": ["kind", "type", "tweet_type", "النوع"],
    "likes": ["likes", "like_count", "favorite_count", "favorites", "الإعجابات"],
    "reposts": ["reposts", "retweets", "retweet_count", "إعادة النشر"],
    "replies": ["replies", "reply_count", "الردود"],
    "quotes": ["quotes", "quote_count"],
    "views": ["views", "view_count", "impression_count", "المشاهدات"],
    "conversation_id": ["conversation_id"],
    "in_reply_to_id": ["in_reply_to_id", "in_reply_to_status_id", "in_reply_to_status_id_str", "reply_to_id"],
    "referenced_id": ["referenced_id", "quoted_id", "retweeted_id", "quoted_status_id"],
    "referenced_text": ["referenced_text", "quoted_text"],
    "referenced_author": ["referenced_author", "retweeted_from", "quoted_author"],
}


def _pick(row: dict, key: str):
    for alias in _ALIASES[key]:
        if alias in row and row[alias] not in (None, ""):
            return row[alias]
    return None


def _to_int(v) -> int:
    try:
        return int(float(str(v).replace(",", "")))
    except (TypeError, ValueError):
        return 0


def _to_dt(v) -> datetime | None:
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v / 1000 if v > 1e11 else v, tz=timezone.utc)
    s = str(v).strip()
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        try:
            dt = parsedate_to_datetime(s)  # صيغة X القديمة: Wed Oct 10 20:19:24 +0000 2018
        except (TypeError, ValueError):
            try:
                dt = datetime.strptime(s, "%a %b %d %H:%M:%S %z %Y")
            except ValueError:
                return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _kind(raw, text: str, row: dict) -> str:
    r = str(raw or "").lower()
    if r in ("repost", "retweet", "rt", "retweeted") or text.startswith("RT @"):
        return "repost"
    if r in ("quote", "quoted"):
        return "quote"
    if r in ("reply", "replied_to") or _pick(row, "in_reply_to_id"):
        return "reply"
    return "original"


def row_to_post(row: dict) -> Post | None:
    pid = _pick(row, "id")
    text = str(_pick(row, "text") or "")
    if pid is None or not text:
        return None
    username = str(_pick(row, "author_username") or "").lstrip("@")
    if isinstance(row.get("user"), dict):  # صيغة X المتداخلة
        username = row["user"].get("screen_name") or row["user"].get("username") or username
    media = []
    raw_media = row.get("media") or []
    if isinstance(raw_media, str):
        raw_media = [{"url": u} for u in raw_media.split("|") if u.strip()]
    for m in raw_media:
        if isinstance(m, str):
            m = {"url": m}
        url = m.get("url") or m.get("media_url_https") or ""
        mtype = m.get("type") or ("video" if url.lower().split("?")[0].endswith((".mp4", ".mov", ".m3u8")) else "photo")
        media.append(Media(type=mtype, url=url, preview_url=m.get("preview_url", "") or "",
                           duration_ms=m.get("duration_ms"), alt_text=m.get("alt_text", "") or ""))
    return Post(
        id=str(pid), text=text, author_username=username,
        author_name=str(_pick(row, "author_name") or "") if not isinstance(row.get("user"), dict)
        else str(row["user"].get("name", "")),
        author_id=str(_pick(row, "author_id") or ""),
        created_at=_to_dt(_pick(row, "created_at")), lang=str(_pick(row, "lang") or ""),
        kind=_kind(_pick(row, "kind"), text, row),
        likes=_to_int(_pick(row, "likes")), reposts=_to_int(_pick(row, "reposts")),
        replies=_to_int(_pick(row, "replies")), quotes=_to_int(_pick(row, "quotes")),
        views=_to_int(_pick(row, "views")) if _pick(row, "views") is not None else None,
        hashtags=row.get("hashtags") if isinstance(row.get("hashtags"), list) else extract_hashtags(text),
        urls=row.get("urls") if isinstance(row.get("urls"), list) else extract_urls(text),
        mentions=row.get("mentions") if isinstance(row.get("mentions"), list) else extract_mentions(text),
        media=media, conversation_id=str(_pick(row, "conversation_id") or ""),
        in_reply_to_id=str(_pick(row, "in_reply_to_id") or ""),
        referenced_id=str(_pick(row, "referenced_id") or ""),
        referenced_text=str(_pick(row, "referenced_text") or ""),
        referenced_author=str(_pick(row, "referenced_author") or "").lstrip("@"))


class FileProvider(DataProvider):
    name = "file"

    def __init__(self, data_dir: Path | str | None = None):
        super().__init__()
        self.dir = Path(data_dir) if data_dir else get_settings().file_data_dir
        self._posts: dict[str, Post] = {}
        self._users: dict[str, User] = {}
        self._loaded = False

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if not self.dir.exists():
            return
        for path in sorted(self.dir.rglob("*")):
            if path.suffix.lower() not in (".json", ".jsonl", ".csv") or not path.is_file():
                continue
            try:
                rows = self._read(path)
            except Exception as exc:  # ملف تالف لا يوقف بقية الملفات
                log.warning("تعذّرت قراءة %s: %s", path.name, exc)
                self.notes.append(f"تعذّرت قراءة الملف {path.name}")
                continue
            if path.stem.lower() == "users":
                for u in rows:
                    self._add_user(u)
                continue
            for row in rows:
                if not isinstance(row, dict):
                    continue
                post = row_to_post(row)
                if post:
                    self._posts.setdefault(post.id, post)

    @staticmethod
    def _read(path: Path) -> list:
        suffix = path.suffix.lower()
        if suffix == ".csv":
            with path.open(encoding="utf-8-sig", newline="") as fh:
                return list(csv.DictReader(fh))
        text = path.read_text(encoding="utf-8-sig")
        if suffix == ".jsonl":
            return [json.loads(line) for line in text.splitlines() if line.strip()]
        data = json.loads(text)
        if isinstance(data, dict):
            for key in ("data", "posts", "tweets", "users", "items"):
                if isinstance(data.get(key), list):
                    return data[key]
            return list(data.values()) if all(isinstance(v, dict) for v in data.values()) else [data]
        return data

    def _add_user(self, u: dict) -> None:
        username = str(u.get("username") or u.get("screen_name") or "").lstrip("@")
        if not username:
            return
        self._users[username.lower()] = User(
            id=str(u.get("id", "")), username=username, name=u.get("name", "") or "",
            bio=u.get("bio") or u.get("description") or "",
            declared_location=u.get("declared_location") or u.get("location") or "",
            created_at=_to_dt(u.get("created_at")), followers=u.get("followers"),
            following=u.get("following"), posts_count=u.get("posts_count"),
            verified=u.get("verified"), verified_type=u.get("verified_type", "") or "",
            urls=u.get("urls") or [])

    # ------------------------------------------------------------ الواجهة

    async def get_user(self, username: str) -> User:
        self._load()
        key = username.lower()
        if key in self._users:
            return self._users[key]
        for p in self._posts.values():
            if p.author_username.lower() == key:
                self.notes.append("بيانات الحساب المعلنة غير موجودة في الملفات؛ المتاح الاسم واليوزر فقط")
                return User(username=p.author_username, name=p.author_name, id=p.author_id)
        raise XIError("not_found", f"لا توجد بيانات للحساب @{username} في مجلد الاستيراد")

    async def get_user_posts(self, username, limit, start, end, kinds):
        self._load()
        key = username.lower()
        posts = [p for p in self._posts.values() if p.author_username.lower() == key and p.kind in kinds
                 and self._in_range(p, start, end)]
        posts.sort(key=lambda p: p.created_at or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
        return posts[:limit]

    @staticmethod
    def _in_range(p: Post, start, end) -> bool:
        if p.created_at is None:
            return True  # منشور بلا تاريخ: لا نستبعده، ويُذكر نقص التواريخ في حدود العينة
        return (start is None or p.created_at >= start) and (end is None or p.created_at <= end)

    async def search_posts(self, query, limit, start, end, buckets=8):
        self._load()
        tags, words = query_terms(query)
        matched = []
        for p in self._posts.values():
            if not self._in_range(p, start, end):
                continue
            ptags = {normalize(h) for h in p.hashtags}
            ntext = normalize(p.text)
            if (tags and tags & ptags) or (words and all(w in ntext for w in words)) or (not tags and not words):
                matched.append(p)
        dated = [p for p in matched if p.created_at]
        if len(matched) <= limit or not dated:
            return matched[:limit]
        # توزيع زمني: نصيب متساوٍ من كل شريحة بدل أحدث المنشورات فقط
        dated.sort(key=lambda p: p.created_at)
        lo, hi = dated[0].created_at, dated[-1].created_at
        span = (hi - lo) / buckets if hi > lo else None
        groups: list[list[Post]] = [[] for _ in range(buckets)]
        for p in dated:
            idx = min(buckets - 1, int((p.created_at - lo) / span)) if span else 0
            groups[idx].append(p)
        out: list[Post] = []
        cursor = [0] * buckets
        while len(out) < limit:
            progressed = False
            for i, g in enumerate(groups):
                if cursor[i] < len(g) and len(out) < limit:
                    # خطوة ثابتة داخل الشريحة لتغطيتها كلها
                    out.append(g[cursor[i]])
                    cursor[i] += 1
                    progressed = True
            if not progressed:
                break
        return out

    async def get_post(self, post_id: str) -> Post:
        self._load()
        if post_id not in self._posts:
            raise XIError("not_found", f"المنشور {post_id} غير موجود في مجلد الاستيراد")
        return self._posts[post_id]

    async def get_conversation(self, post: Post, limit: int = 50) -> list[Post]:
        self._load()
        conv = post.conversation_id or post.id
        out = [p for p in self._posts.values() if p.id != post.id and (
            (p.conversation_id and p.conversation_id == conv) or p.in_reply_to_id == post.id
            or p.id == post.in_reply_to_id)]
        out.sort(key=lambda p: p.created_at or datetime.min.replace(tzinfo=timezone.utc))
        return out[:limit]

    async def get_quotes(self, post_id: str, limit: int = 20) -> list[Post]:
        self._load()
        return [p for p in self._posts.values() if p.kind == "quote" and p.referenced_id == post_id][:limit]
