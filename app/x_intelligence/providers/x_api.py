"""مزوّد X API الرسمي (v2) بمفتاح Bearer.

يتضمن: إعادة المحاولة عند أخطاء الخادم، احترام حد الطلبات (429 مع x-rate-limit-reset)،
تحديد معدّل الطلبات، وجلب موزّع زمنياً للبحث.
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone

import httpx

from ..config import get_settings
from ..models import Media, Post, User, XIError, log, now_utc
from .base import DataProvider

TWEET_FIELDS = ("id,text,author_id,created_at,lang,public_metrics,entities,conversation_id,"
                "in_reply_to_user_id,referenced_tweets,attachments,note_tweet")
USER_FIELDS = "id,name,username,description,location,created_at,public_metrics,verified,verified_type,url,entities"
MEDIA_FIELDS = "media_key,type,url,preview_image_url,duration_ms,variants,alt_text"
EXPANSIONS = "author_id,attachments.media_keys,referenced_tweets.id,referenced_tweets.id.author_id"


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


class XApiProvider(DataProvider):
    name = "x_api"

    def __init__(self, token: str | None = None, base_url: str | None = None,
                 transport: httpx.AsyncBaseTransport | None = None, min_interval: float = 0.35):
        super().__init__()
        s = get_settings()
        self._token = token or s.x_bearer_token
        if not self._token:
            raise XIError("x_api_not_configured",
                          "لم يُضبط مفتاح X API. ضع XI_X_BEARER_TOKEN في ملف .env")
        self._scope = s.x_search_scope
        self._max_wait = s.x_max_rate_wait
        self._client = httpx.AsyncClient(
            base_url=base_url or s.x_api_base,
            headers={"Authorization": f"Bearer {self._token}", "User-Agent": "x-intelligence-mcp"},
            timeout=30, transport=transport)
        self._lock = asyncio.Lock()
        self._last = 0.0
        self._min_interval = min_interval
        self._user_ids: dict[str, str] = {}

    async def aclose(self) -> None:
        await self._client.aclose()

    # ------------------------------------------------------------ الطلبات

    async def _get(self, path: str, params: dict) -> dict:
        params = {k: v for k, v in params.items() if v not in (None, "")}
        attempt = 0
        while True:
            attempt += 1
            async with self._lock:  # تحديد المعدّل: طلب واحد في كل فاصل
                gap = self._min_interval - (time.monotonic() - self._last)
                if gap > 0:
                    await asyncio.sleep(gap)
                self._last = time.monotonic()
            try:
                r = await self._client.get(path, params=params)
            except httpx.HTTPError as exc:
                if attempt >= 3:
                    raise XIError("x_api_network", f"تعذّر الاتصال بـ X API: {exc}") from exc
                await asyncio.sleep(1.5 * attempt)
                continue
            if r.status_code == 429:
                reset = int(r.headers.get("x-rate-limit-reset", "0") or 0)
                wait = max(1, reset - int(time.time())) if reset else 15
                if wait > self._max_wait or attempt >= 3:
                    raise XIError("x_api_rate_limited",
                                  f"بلغ الحساب حد الطلبات في X API. يُعاد الضبط بعد {wait} ثانية",
                                  {"retry_after_seconds": wait})
                log.warning("X API rate limit; waiting %ss", wait)
                await asyncio.sleep(wait)
                continue
            if r.status_code >= 500:
                if attempt >= 3:
                    raise XIError("x_api_server", f"خطأ من خادم X API ({r.status_code})")
                await asyncio.sleep(1.5 * attempt)
                continue
            if r.status_code in (401, 403):
                raise XIError("x_api_forbidden",
                              f"رفض X API الطلب ({r.status_code}). تحقق من المفتاح ومن صلاحيات الباقة لهذا المسار",
                              {"path": path, "body": r.text[:300]})
            if r.status_code == 404:
                raise XIError("not_found", "العنصر المطلوب غير موجود أو غير متاح")
            if r.status_code >= 400:
                raise XIError("x_api_bad_request", f"طلب غير مقبول ({r.status_code}): {r.text[:300]}")
            return r.json()

    # ------------------------------------------------------------ التحويل

    @staticmethod
    def _user(u: dict) -> User:
        pm = u.get("public_metrics") or {}
        urls = []
        ent = u.get("entities") or {}
        for sect in ("url", "description"):
            for item in (ent.get(sect) or {}).get("urls", []) or []:
                link = item.get("expanded_url") or item.get("url")
                if link:
                    urls.append(link)
        if u.get("url") and not urls:
            urls.append(u["url"])
        return User(
            id=str(u.get("id", "")), username=u.get("username", ""), name=u.get("name", ""),
            bio=u.get("description", "") or "", declared_location=u.get("location", "") or "",
            created_at=_parse_dt(u.get("created_at")),
            followers=pm.get("followers_count"), following=pm.get("following_count"),
            posts_count=pm.get("tweet_count"), verified=u.get("verified"),
            verified_type=u.get("verified_type", "") or "", urls=urls)

    @staticmethod
    def _full_text(t: dict) -> str:
        note = (t.get("note_tweet") or {}).get("text")
        return note or t.get("text", "") or ""

    def _posts(self, payload: dict) -> list[Post]:
        inc = payload.get("includes") or {}
        users = {u["id"]: u for u in inc.get("users", [])}
        media = {m["media_key"]: m for m in inc.get("media", [])}
        ref_tweets = {t["id"]: t for t in inc.get("tweets", [])}
        data = payload.get("data") or []
        if isinstance(data, dict):
            data = [data]
        out = []
        for t in data:
            author = users.get(t.get("author_id", ""), {})
            kind, ref_id, reply_to = "original", "", ""
            for ref in t.get("referenced_tweets") or []:
                if ref.get("type") == "retweeted":
                    kind, ref_id = "repost", ref.get("id", "")
                elif ref.get("type") == "quoted" and kind != "repost":
                    kind, ref_id = "quote", ref.get("id", "")
                elif ref.get("type") == "replied_to":
                    reply_to = ref.get("id", "")
                    if kind == "original":
                        kind = "reply"
            text = self._full_text(t)
            ref = ref_tweets.get(ref_id) or {}
            ref_text = self._full_text(ref) if ref else ""
            ref_author = users.get(ref.get("author_id", ""), {}).get("username", "") if ref else ""
            if kind == "repost" and ref_text:
                text = ref_text  # نص إعادة النشر يصل مقطوعاً؛ نستخدم النص الأصلي الكامل
            ent = t.get("entities") or {}
            pm = t.get("public_metrics") or {}
            medias = []
            for key in (t.get("attachments") or {}).get("media_keys", []) or []:
                m = media.get(key)
                if not m:
                    continue
                url = m.get("url", "") or ""
                if m.get("type") in ("video", "animated_gif"):
                    variants = [v for v in m.get("variants", []) if v.get("content_type") == "video/mp4"]
                    if variants:
                        url = max(variants, key=lambda v: v.get("bit_rate", 0)).get("url", "")
                medias.append(Media(type=m.get("type", "photo"), url=url,
                                    preview_url=m.get("preview_image_url", "") or "",
                                    duration_ms=m.get("duration_ms"), alt_text=m.get("alt_text", "") or ""))
            out.append(Post(
                id=str(t["id"]), text=text, author_username=author.get("username", ""),
                author_name=author.get("name", ""), author_id=str(t.get("author_id", "")),
                created_at=_parse_dt(t.get("created_at")), lang=t.get("lang", "") or "", kind=kind,
                likes=pm.get("like_count", 0), reposts=pm.get("retweet_count", 0),
                replies=pm.get("reply_count", 0), quotes=pm.get("quote_count", 0),
                views=pm.get("impression_count"),
                hashtags=[h.get("tag", "") for h in ent.get("hashtags", []) or []],
                urls=[u.get("expanded_url") or u.get("url", "") for u in ent.get("urls", []) or []
                      if not u.get("media_key")],
                mentions=[m.get("username", "") for m in ent.get("mentions", []) or []],
                media=medias, conversation_id=str(t.get("conversation_id", "") or ""),
                in_reply_to_id=reply_to, referenced_id=ref_id, referenced_text=ref_text,
                referenced_author=ref_author))
        return out

    def _tweet_params(self) -> dict:
        return {"tweet.fields": TWEET_FIELDS, "user.fields": USER_FIELDS,
                "media.fields": MEDIA_FIELDS, "expansions": EXPANSIONS}

    # ------------------------------------------------------------ الواجهة

    async def get_user(self, username: str) -> User:
        payload = await self._get(f"/users/by/username/{username}", {"user.fields": USER_FIELDS})
        if not payload.get("data"):
            raise XIError("not_found", f"الحساب @{username} غير موجود أو غير متاح")
        user = self._user(payload["data"])
        self._user_ids[username.lower()] = user.id
        return user

    async def _paged(self, path: str, params: dict, limit: int, token_key: str = "pagination_token") -> list[Post]:
        out: list[Post] = []
        token = None
        while len(out) < limit:
            page = dict(params)
            page["max_results"] = max(10, min(100, limit - len(out)))
            if token:
                page[token_key] = token
            payload = await self._get(path, page)
            out.extend(self._posts(payload))
            token = (payload.get("meta") or {}).get("next_token")
            if not token:
                break
        return out[:limit]

    async def get_user_posts(self, username, limit, start, end, kinds):
        uid = self._user_ids.get(username.lower()) or (await self.get_user(username)).id
        params = self._tweet_params()
        exclude = []
        if "reply" not in kinds:
            exclude.append("replies")
        if "repost" not in kinds:
            exclude.append("retweets")
        if exclude:
            params["exclude"] = ",".join(exclude)
        if start:
            params["start_time"] = _iso(start)
        if end:
            params["end_time"] = _iso(end)
        posts = await self._paged(f"/users/{uid}/tweets", params, limit)
        return [p for p in posts if p.kind in kinds]

    async def search_posts(self, query, limit, start, end, buckets=8):
        path = "/tweets/search/all" if self._scope == "all" else "/tweets/search/recent"
        if self._scope != "all":
            floor = now_utc() - timedelta(days=7) + timedelta(minutes=1)
            if start < floor:
                self.notes.append("بحث X API الحديث يغطي آخر 7 أيام فقط؛ قُصّت بداية الفترة. "
                                  "للفترات الأقدم اضبط XI_X_SEARCH_SCOPE=all مع صلاحية الأرشيف الكامل")
                start = floor
            ceiling = now_utc() - timedelta(seconds=15)
            end = min(end, ceiling)
            if start >= end:
                raise XIError("invalid_range", "الفترة المطلوبة خارج نطاق البحث المتاح (آخر 7 أيام)")
        buckets = max(1, min(buckets, max(1, limit // 10)))
        span = (end - start) / buckets
        per = max(10, -(-limit // buckets))
        out: dict[str, Post] = {}
        for i in range(buckets):
            b_start, b_end = start + span * i, start + span * (i + 1)
            params = self._tweet_params()
            params.update({"query": query, "start_time": _iso(b_start), "end_time": _iso(b_end)})
            for p in await self._paged(path, params, per, token_key="next_token"):
                out.setdefault(p.id, p)
        return list(out.values())

    async def get_post(self, post_id: str) -> Post:
        payload = await self._get(f"/tweets/{post_id}", self._tweet_params())
        posts = self._posts(payload)
        if not posts:
            raise XIError("not_found", "المنشور غير موجود أو غير متاح")
        return posts[0]

    async def get_conversation(self, post: Post, limit: int = 50) -> list[Post]:
        conv = post.conversation_id or post.id
        path = "/tweets/search/all" if self._scope == "all" else "/tweets/search/recent"
        params = self._tweet_params()
        params["query"] = f"conversation_id:{conv}"
        try:
            posts = await self._paged(path, params, limit, token_key="next_token")
        except XIError as exc:
            self.notes.append(f"تعذّر جلب سلسلة المحادثة: {exc.message}")
            posts = []
        ids = {p.id for p in posts}
        # المنشور الأب قد يكون أقدم من نافذة البحث؛ نجلبه مباشرة
        if post.in_reply_to_id and post.in_reply_to_id not in ids:
            try:
                posts.append(await self.get_post(post.in_reply_to_id))
            except XIError:
                pass
        return [p for p in posts if p.id != post.id]

    async def get_quotes(self, post_id: str, limit: int = 20) -> list[Post]:
        try:
            return await self._paged(f"/tweets/{post_id}/quote_tweets", self._tweet_params(), limit)
        except XIError as exc:
            self.notes.append(f"تعذّر جلب الاقتباسات: {exc.message}")
            return []
