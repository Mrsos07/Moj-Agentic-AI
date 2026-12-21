"""
verify_topic_video.py — فيديو الموضوع للمنشور بعد كتابة المحتوى (الفيديو أولاً متى طابق).

بلا شبكة ولا X: قارئ X ونموذج وفحص رؤية وPixabay كلها وهمية.

    .\\venv\\Scripts\\python.exe verify_topic_video.py
"""
from __future__ import annotations

import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

FAILED: list = []


def check(name, ok, detail=""):
    print(f"  {'✅' if ok else '❌'} {name}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED.append(name)


from app.aeos.capabilities import handlers as H  # noqa: E402
from app.aeos.capabilities.base import CapabilityRequest  # noqa: E402
from app.aeos.employee import stock_media as SM  # noqa: E402
from app.aeos.employee import topic_video as TV  # noqa: E402
from app.aeos.employee.models import EmployeeConfig, Persona  # noqa: E402
from app.aeos.mcp.base import MCPResponse  # noqa: E402

SM._USED_PATH = Path(tempfile.mkdtemp()) / "used.json"
SM.available = lambda c: True
SM._vision_ok = lambda text, cand: True
NOW = datetime.now(timezone.utc)
POST = "حريق كبير في غابات الباحة والدفاع المدني يواصل السيطرة على النيران منذ الصباح"


def xdate(days):
    return (NOW - timedelta(days=days)).strftime("%a %b %d %H:%M:%S +0000 %Y")


class FakeLLM:
    available = True

    def __init__(self, filmable=True):
        self.filmable, self.calls = filmable, []

    def complete_json(self, system="", prompt="", **kw):
        self.calls.append(system[:40])
        if "filmable" in system:
            return {"filmable": self.filmable, "x_query": "حريق غابات الباحة", "stock_queries": ["forest fire"]}
        if '"misleading"' in system:
            return {"match": True, "misleading": False}
        if "scores" in system:
            lines = [ln for ln in prompt.splitlines() if ln[:3].strip().rstrip(".").isdigit()]
            return {"scores": [{"n": i + 1, "score": 9 if ("حريق" in ln or "fire" in ln) else 3}
                               for i, ln in enumerate(lines)]}
        return {}


class FakeMCP:
    """X: بحث فيديو وread_tweet؛ Pixabay: بحث فيديو؛ X للكتابة: يسجّل ويمكن أن يُفشل الرفع."""

    def __init__(self, tweets, details, pixabay=None, fail_upload=False):
        self.tweets, self.details, self.pixabay, self.fail_upload = tweets, details, pixabay or [], fail_upload
        self.calls, self.posts = [], []

    def has(self, name):
        return True

    def call(self, req):
        self.calls.append((req.tool, dict(req.params)))
        if req.tool == "search_tweets":
            return MCPResponse.ok(tweets=self.tweets)
        if req.tool == "read_tweet":
            d = self.details.get(req.params["url"])
            return MCPResponse.ok(**d) if d else MCPResponse.fail("not found")
        if req.tool == "search_videos":
            return MCPResponse.ok(results=self.pixabay)
        if req.tool == "search_images":
            return MCPResponse.ok(results=[])
        if req.tool in ("post_tweet", "post_thread"):
            self.posts.append(dict(req.params))
            if self.fail_upload and req.params.get("media_url"):
                return MCPResponse.fail("upload failed: processing error")
            return MCPResponse.ok(tweet_url="https://x.com/acc/status/777")
        return MCPResponse.ok()


def cand(n, text, handle):
    return {"url": f"https://x.com/{handle}/status/{5000 + n}", "text": text, "handle": f"@{handle}"}


def detail(n, handle, seconds=30, days=1, video=True):
    url = f"https://x.com/{handle}/status/{5000 + n}"
    media = [{"type": "video", "url": f"https://video.twimg.com/v{n}.mp4", "preview_url": f"https://pbs.twimg.com/p{n}.jpg",
              "duration_ms": seconds * 1000}] if video else [{"type": "photo", "url": "https://pbs.twimg.com/i.jpg"}]
    return {url: {"tweet": {"id": str(5000 + n), "url": url, "handle": f"@{handle}", "created_at": xdate(days),
                            "media": media, "text": "فيديو الحريق"}}}


def ctx(mcp, llm=None, **rules):
    cfg = EmployeeConfig(id=f"e{len(rules)}{id(mcp) % 9999}", user_id=1, platform="x", account_username="acc",
                         persona=Persona(display_name="t", interests=["أخبار"]),
                         business_rules={"topic_video_deep_check": False, "final_guard": False, **rules})
    return SimpleNamespace(config=cfg, llm=llm or FakeLLM(), mcp=mcp, scratch={}, budget=None,
                           event=SimpleNamespace(payload={}), emit_progress=lambda *a, **k: None,
                           memory=SimpleNamespace(remember=lambda *a, **k: None))


vision = {}
TV._vision_check = lambda text, preview: vision.get(preview, True)

# ═════════════════════════ 1) فيديو X منسوب ═════════════════════════
print("1) فيديو X حقيقي للحدث: رفع mp4 مع نسبة المصدر")
tw = [cand(1, "فيديو حريق غابات الباحة الآن", "civil"), cand(2, "إعلان عروض الجمعة", "shop")]
m1 = FakeMCP(tw, {**detail(1, "civil")})
c1 = ctx(m1)
r1 = TV.find(c1, POST)
check("يُختار فيديو الحدث ويُرفع mp4 بنسبة «🎥 @المصدر»", r1 and r1["mode"] == "upload"
      and r1["media_url"] == "https://video.twimg.com/v1.mp4" and r1["text_suffix"] == "\n🎥 @civil", r1)
check("بديل التضمين المنسوب جاهز إن فشل الرفع", r1["fallback_suffix"].endswith("/status/5001/video/1"))
search = next(p for t, p in m1.calls if t == "search_tweets")
check("البحث في X بفيديو أصلي فقط ودون الردود، بحساب الموظف", "filter:native_video" in search["query"]
      and "-filter:replies" in search["query"] and "حريق" in search["query"], search)
check("الإعلان (مطابقة ضعيفة) لا يُقرأ أصلاً", not any(p.get("url", "").endswith("5002") for t, p in m1.calls if t == "read_tweet"))
check("سجل القرار في الدورة", c1.scratch["topic_video"]["picked"]["source"] == "x"
      and c1.scratch["topic_video"]["plan"]["x_query"])
c1c = SimpleNamespace(**{**vars(c1), "scratch": {}})
check("الموظف نفسه لا يأخذ الفيديو نفسه مرة ثانية خلال 30 يوماً", TV.find(c1c, POST) is None)
other = ctx(m1)
other.config.id = "another-employee"
check("موظف آخر يمكنه استخدامه", (TV.find(other, POST) or {}).get("media_url") == r1["media_url"])

mp = FakeMCP([cand(30, "حريق الباحة معاينة", "prev")], detail(30, "prev"))
cpv = ctx(mp)
cpv.config.id = "preview-employee"
first_pv = TV.find(cpv, POST, preview=True)
cpv.scratch = {}
second_pv = TV.find(cpv, POST, preview=True)
check("المعاينة (أداة اللوحة/المنسّق) لا تستهلك الفيديو: يبقى متاحاً للنشر الفعلي",
      first_pv and second_pv and first_pv["media_url"] == second_pv["media_url"]
      and "x:5030" not in (SM._used().get("preview-employee") or {}))

# ═════════════════════════ 2) التضمين والضوابط ═════════════════════════
print("2) التضمين المنسوب والضوابط")
m2 = FakeMCP([cand(3, "حريق الباحة مباشر", "news")], detail(3, "news", seconds=200))
r2 = TV.find(ctx(m2), POST)
check("فيديو أطول من حد الرفع (140 ث) ⇒ تضمين منسوب بلا تنزيل", r2 and r2["mode"] == "embed" and r2["media_url"] == ""
      and r2["text_suffix"].endswith("/status/5003/video/1"), r2)
m3 = FakeMCP([cand(4, "حريق الباحة", "news2")], detail(4, "news2"))
r3 = TV.find(ctx(m3, topic_video_mode="embed"), POST)
check("إعداد الموظف embed ⇒ تضمين دائماً", r3 and r3["mode"] == "embed")
m4 = FakeMCP([cand(5, "حريق الباحة قديم", "old"), cand(6, "حريق الباحة اليوم", "fresh")],
             {**detail(5, "old", days=40), **detail(6, "fresh")})
r4 = TV.find(ctx(m4), POST)
check("فيديو أقدم من 14 يوماً يُتجاوز (لا لقطات قديمة كأنها جديدة)", r4 and r4["handle"] == "@fresh", r4)
m5 = FakeMCP([cand(7, "حريق الباحة من حسابي", "acc"), cand(8, "حريق الباحة", "other")],
             {**detail(7, "acc"), **detail(8, "other")})
check("لا فيديو من حساب الموظف نفسه", TV.find(ctx(m5), POST)["handle"] == "@other")
vision["https://pbs.twimg.com/p9.jpg"] = False
m6 = FakeMCP([cand(9, "حريق الباحة", "bad"), cand(10, "حريق الباحة", "good")], {**detail(9, "bad"), **detail(10, "good")})
c6 = ctx(m6)
r6 = TV.find(c6, POST)
check("رفض فحص الرؤية (مطابقة/سلامة) ⇒ المرشّح التالي", r6["handle"] == "@good"
      and any("رفضه فحص الرؤية" in t for t in c6.scratch["topic_video"]["trail"]), c6.scratch["topic_video"])
m7 = FakeMCP([cand(11, "حريق الباحة", "photo")], detail(11, "photo", video=False))
check("تغريدة بلا ملف فيديو قابل للقراءة ⇒ لا اختيار منها", (TV.find(ctx(m7, topic_video_sources=["x"]), POST)) is None)
long_text = "ح" * 278
check("النص لا يتسع للنسبة ولا للرابط ⇒ لا فيديو X",
      TV.find(ctx(FakeMCP([cand(12, "حريق", "n")], detail(12, "n")), topic_video_sources=["x"]), long_text) is None)
check("النص يتسع للرابط فقط ⇒ تضمين", TV._decide_x(ctx(m1), "ح" * 245, {
    "handle": "@" + "h" * 40, "tweet_url": "https://x.com/h/status/1", "video_url": "u", "seconds": 10}, [])["mode"] == "embed")

# ═════════════════════════ 3) الفحص العميق ═════════════════════════
print("3) الفحص العميق: لقطات + كلام الفيديو نفسه قبل اعتماده")
from app.aeos.employee import interaction_intel as II  # noqa: E402

_orig_now = II.analyze_now
II.analyze_now = lambda c, kind, target: {"ok": True, "data": {"summary": "حريق غابات ودخان كثيف" if "v13" in target
                                                                else "مباراة كرة قدم", "transcript": {"text": ""}}}


class DeepLLM(FakeLLM):
    def complete_json(self, system="", prompt="", **kw):
        if '"misleading"' in system:
            return {"match": "حريق" in prompt.split("ملخص فيديو مرشّح")[1], "misleading": False}
        return super().complete_json(system, prompt, **kw)


try:
    m8 = FakeMCP([cand(14, "حريق الباحة", "wrong"), cand(13, "حريق الباحة", "right")],
                 {**detail(14, "wrong"), **detail(13, "right")})
    c8 = ctx(m8, DeepLLM(), topic_video_deep_check=True)
    r8 = TV.find(c8, POST)
    check("فيديو لا يطابق بعد تحليل لقطاته وكلامه ⇒ يُرفض، والمطابق يُعتمد", r8 and r8["handle"] == "@right"
          and any("الفحص العميق (لقطات + كلام) لا يطابق" in t for t in c8.scratch["topic_video"]["trail"]),
          c8.scratch["topic_video"]["trail"])
finally:
    II.analyze_now = _orig_now

# ═════════════════════════ 4) المخزون والبدائل ═════════════════════════
print("4) لا فيديو X مطابق ⇒ فيديو مخزون مرخّص، وإلا مسار الصور المعتاد")
pix = [{"id": 77, "kind": "video", "url": "https://cdn.pixabay.com/fire.mp4", "tags": "forest fire smoke",
        "duration": 20, "size": 5_000_000, "preview": "https://cdn.pixabay.com/p.jpg", "page_url": "https://pixabay.com/v/77"}]
m9 = FakeMCP([], {}, pixabay=pix)
c9 = ctx(m9)
r9 = TV.find(c9, POST)
check("فيديو Pixabay مطابق (رفع بلا نسبة — مرخّص)", r9 and r9["source"] == "pixabay" and r9["media_url"].endswith("fire.mp4")
      and r9["text_suffix"] == "", r9)
check("بحث المخزون بكلمات المخطّط ونوع فيديو فقط", any(t == "search_videos" and p["q"] == "forest fire" for t, p in m9.calls)
      and not any(t == "search_images" for t, _ in m9.calls))
check("لا X ولا مخزون ⇒ None (تكمل الصورة ثم التوليد)", TV.find(ctx(FakeMCP([], {})), POST) is None)
nl = FakeLLM(filmable=False)
m10 = FakeMCP(tw, detail(1, "civil"))
check("منشور رأي/تحليل بلا مشهد ⇒ لا بحث فيديو أصلاً", TV.find(ctx(m10, nl), POST) is None
      and not any(t == "search_tweets" for t, _ in m10.calls))
check("الإطفاء لموظف (topic_video=off)", TV.find(ctx(FakeMCP(tw, detail(1, "civil")), topic_video="off"), POST) is None)

# ═════════════════════════ 5) داخل قدرة النشر ═════════════════════════
print("5) قدرة النشر: الفيديو بعد كتابة المحتوى وقبل النشر")
stock_calls = []
_orig_stock, _orig_gen = H._stock_media, H._maybe_generate_image
H._stock_media = lambda *a, **k: stock_calls.append(1) or "https://cdn.pixabay.com/img.jpg"
H._maybe_generate_image = lambda *a, **k: ""
try:
    mp = FakeMCP([cand(20, "حريق الباحة", "src")], detail(20, "src"))
    cp = ctx(mp)
    res = H.PublishContentCapability().execute(CapabilityRequest("publish_content", {"text": POST}), cp)
    post = mp.posts[-1]
    check("المنشور يُنشر بفيديو الحدث مع نسبة المصدر، بلا صورة مخزون", res.success
          and post["media_url"] == "https://video.twimg.com/v20.mp4" and post["text"].endswith("🎥 @src") and not stock_calls,
          (res.error, post))
    mf = FakeMCP([cand(21, "حريق الباحة", "src2")], detail(21, "src2"), fail_upload=True)
    cf = ctx(mf)
    resf = H.PublishContentCapability().execute(CapabilityRequest("publish_content", {"text": POST}), cf)
    check("فشل رفع الفيديو ⇒ إعادة بتضمين منسوب (رابط) بلا ملف ولا نسبة لفيديو غير مرفق",
          resf.success and len(mf.posts) == 2 and mf.posts[1]["media_url"] == ""
          and mf.posts[1]["text"].endswith("/status/5021/video/1") and "🎥" not in mf.posts[1]["text"], mf.posts)
    mn = FakeMCP([], {})
    resn = H.PublishContentCapability().execute(CapabilityRequest("publish_content", {"text": POST}), ctx(mn))
    check("بلا فيديو ⇒ المسار المعتاد (صورة المخزون)", resn.success and stock_calls and mn.posts[-1]["media_url"].endswith("img.jpg"))
    stock_calls.clear()
    mt = FakeMCP([cand(22, "حريق الباحة", "src3")], detail(22, "src3"))
    ct = ctx(mt)
    H.PublishThreadCapability().execute(CapabilityRequest("publish_thread", {"texts": [POST, "الجزء الثاني من الثريد عن الحريق"]}), ct)
    tp = mt.posts[-1] if mt.posts else {}
    check("الثريد: الفيديو برأسه والنسبة في الجزء الأول فقط", tp.get("media_url") == "https://video.twimg.com/v22.mp4"
          and tp["texts"][0].endswith("🎥 @src3") and "🎥" not in tp["texts"][1], tp)
    src_vid = H._topic_video_step(ctx(FakeMCP(tw, detail(1, "civil"))), POST, "https://video.twimg.com/own.mp4",
                                  CapabilityRequest("publish_content", {}))
    check("ميديا المصدر إن كانت فيديو تبقى كما هي", src_vid[1].endswith("own.mp4") and src_vid[2] is None)
finally:
    H._stock_media, H._maybe_generate_image = _orig_stock, _orig_gen

print()
if FAILED:
    print(f"❌ {len(FAILED)} فشل")
    sys.exit(1)
print("✅ كل فحوص فيديو الموضوع نجحت")
