"""
verify_x_intelligence.py — أداة X Intelligence داخل محرك AEOS (فهم المنشور قبل التفاعل).

بلا شبكة ولا X: نموذج وهمي يعيد أحكاماً بصيغة الأداة، ونقل HTTP وهمي لفحص الروابط، وقاعدة الأداة في مجلد مؤقت.

    .\\venv\\Scripts\\python.exe verify_x_intelligence.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")
TMP = Path(tempfile.mkdtemp(prefix="xi_verify_"))
os.environ["XI_DB_PATH"] = str(TMP / "xi.db")
os.environ["XI_MEDIA_DIR"] = str(TMP / "media")
os.environ["XI_FILE_DATA_DIR"] = str(TMP / "import")
os.environ.pop("AEOS_INTERACTION_INTEL", None)
os.environ["XI_STT_PROVIDER"] = "none"      # لا تنزيل نموذج تفريغ في الاختبار المعزول (التفريغ الحي: §12)

FAILED: list = []


def check(name, ok, detail=""):
    print(f"  {'✅' if ok else '❌'} {name}" + (f"  — {detail}" if detail and not ok else ""))
    if not ok:
        FAILED.append(name)


import httpx  # noqa: E402

from app.aeos.employee import interaction_intel as II  # noqa: E402
from app.aeos.employee.models import EmployeeConfig, Persona  # noqa: E402
from app.aeos.skills.base import ProposedAction  # noqa: E402
from app.x_intelligence.analysis import interaction as XIA  # noqa: E402
from app.x_intelligence.config import get_settings, reset_settings  # noqa: E402

reset_settings()


class FakeLLM:
    """يعيد ما تطلبه الأداة: تفسير المنشور، ثم الأسئلة ونقاط الرد. يسجّل كل مطالبة."""
    available = True

    def __init__(self, sarcastic=False, claims=None, media_essential=False):
        self.prompts, self.sarcastic, self.claims, self.media_essential = [], sarcastic, claims or [], media_essential

    def complete(self, system="", prompt="", **kw):
        self.prompts.append(prompt)
        if "apparent_meaning" in prompt:
            return json.dumps({"apparent_meaning": "انتقاد لقرار رفع الأسعار", "speech_act": "رأي",
                               "is_sarcastic": self.sarcastic, "tone": "حاد", "claims_to_verify": self.claims,
                               "media_essential_to_meaning": self.media_essential, "uncertainties": []},
                              ensure_ascii=False)
        if "questions_raised" in prompt:
            return json.dumps({"questions_raised": ["هل القرار مؤقت؟"],
                               "points_needing_response": ["أثر القرار على الأسر"],
                               "cautions": ["لا تؤكد الأرقام غير الموثقة"]}, ensure_ascii=False)
        return "{}"


def tweet(n, text, handle="user", media="", parent=None):
    t = {"url": f"https://x.com/{handle}/status/{1000 + n}", "text": text, "handle": f"@{handle}",
         "author": handle, "media": media, "created_at": "2026-12-16T08:00:00Z", "likes": "12", "replies": "3"}
    if parent:
        t["in_reply_to"] = {"handle": "@orig", "text": parent}
    return t


def decision(cap, tw, **extra):
    return SimpleNamespace(action=ProposedAction(capability=cap, params={
        "tweet_url": tw["url"], "original_text": tw["text"], "handle": tw["handle"], **extra}),
        to_dict=lambda: {}, explanation="")


def ctx(llm, scratch, rules=None, budget=None, uid="e1"):
    cfg = EmployeeConfig(id=uid, user_id=1, platform="x", account_username="acc",
                         persona=Persona(display_name="t", interests=["الاقتصاد"]), business_rules=rules or {})
    return SimpleNamespace(config=cfg, llm=llm, scratch=scratch, budget=budget, fail_closed=False,
                           event=SimpleNamespace(payload={}), progress=[],
                           emit_progress=lambda text, intent="": None, persona_prompt=lambda: "persona")


XIA.set_transport(httpx.MockTransport(lambda req: httpx.Response(
    200, headers={"content-type": "text/html"}, text="<title>تقرير رسمي</title>")))

# ═════════════════════════ 1) الموضع والحزمة ═════════════════════════
print("1) الحزمة في المسار الصحيح، بلا أسرار ولا جلسة X مستقلة")
pkg = ROOT / "app" / "x_intelligence"
check("الحزمة في app/x_intelligence وبياناتها تحت data/x_intelligence",
      pkg.is_dir() and (pkg / "analysis" / "interaction.py").exists()
      and str(__import__("app.x_intelligence.config", fromlist=["DATA"]).DATA).replace("\\", "/").endswith("data/x_intelligence"))
check("لا مزوّد legacy ولا ملفات كوكيز/مفاتيح داخل الحزمة",
      not (pkg / "providers" / "legacy.py").exists()
      and not any(p.name in (".env", "coo.txt") or p.suffix in (".db", ".json", ".txt", ".csv")
                  for p in pkg.rglob("*") if p.is_file() and "__pycache__" not in p.parts))
check("الإعدادات الافتراضية: مزوّد البيانات وخلفية النموذج من موج، وتضمين محلي بلا نداء خارجي",
      get_settings().data_provider == "aeos" and get_settings().llm_provider == "aeos"
      and get_settings().embed_provider == "local")
out = subprocess.run([sys.executable, "-c", (
    "import sys; sys.modules['sklearn']=None; sys.path.insert(0, r'%s');"
    "import app.aeos.employee.interaction_intel, app.x_intelligence.analysis.interaction; print('ok')") % ROOT],
    capture_output=True, text=True, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
check("مسار الفهم قبل التفاعل يعمل بلا scikit-learn (ليس من متطلبات صورة الخادم)",
      out.stdout.strip() == "ok", out.stderr[-300:])

# ═════════════════════════ 2) التحويل من رصد الدورة ═════════════════════════
print("2) مزوّد موج: المنشور من رصد الدورة فقط")
tw = tweet(1, "ليش رفعوا الأسعار؟ شوفوا التقرير https://example.com/report #الاقتصاد @wizara",
           media="https://pbs.twimg.com/media/abc.jpg", parent="الأسعار ارتفعت 20%")
post = II.to_post(tw)
check("تحويل التغريدة: المعرّف والحساب والوسائط والروابط والوسوم والأب",
      post.id == "1001" and post.author_username == "user" and post.media[0].url.endswith("abc.jpg")
      and post.urls == ["https://example.com/report"] and post.hashtags == ["الاقتصاد"] and post.kind == "reply"
      and post.likes == 12, post)
import asyncio  # noqa: E402

prov = II.AeosProvider({"1001": tw})
conv = asyncio.run(prov.get_conversation(post))
check("المنشور الأب من رصد الدورة", conv and conv[0].text == "الأسعار ارتفعت 20%")
try:
    asyncio.run(prov.get_post("999"))
    check("منشور خارج الرصد ⇒ غير موجود (لا جلب شبكة)", False)
except Exception as exc:  # noqa: BLE001
    check("منشور خارج الرصد ⇒ غير موجود (لا جلب شبكة)", getattr(exc, "code", "") == "not_found")

# ═════════════════════════ 3) التحليل قبل التنفيذ ═════════════════════════
print("3) prepare: تحليل التفاعلات المختارة وتخزين النتيجة")
plain = tweet(2, "قرار رفع أسعار الوقود يرهق الأسر ذات الدخل المحدود ويحتاج مراجعة عاجلة من الجهات المعنية")
llm = FakeLLM(claims=["الأسعار ارتفعت 20%"])
c = ctx(llm, {"timeline": [plain], "decisions": [decision("reply_to_user", plain), decision("like_post", plain)]},
        rules={"interaction_intel_vision": False})
rep = II.prepare(c)
r = c.scratch["interaction_intel"].get(plain["url"])
check("الرد والإعجاب على نفس المنشور ⇒ تحليل واحد", rep["targets"] == 1 and rep["analyzed"] == 1, rep)
check("المخرجات: المقصود ونوع الكلام والتنبيهات ونقاط الرد والادعاءات",
      r and r["apparent_meaning"] == "انتقاد لقرار رفع الأسعار" and r["speech_act"] == "رأي"
      and r["cautions"] and r["points_needing_response"] and r["claims_to_verify"] == ["الأسعار ارتفعت 20%"]
      and r["ready_for_reply"], r)
n1 = len(llm.prompts)
c2 = ctx(llm, {"timeline": [plain], "decisions": [decision("reply_to_user", plain)]},
         rules={"interaction_intel_vision": False})
rep2 = II.prepare(c2)
check("نفس المنشور لاحقاً ⇒ من الذاكرة بلا نداء نموذج", rep2["cached"] == 1 and len(llm.prompts) == n1, rep2)
check("التقرير يدخل تقرير الدورة", "interaction_intel_report" in c.scratch and rep.get("ms") is not None)

tws = [tweet(10 + i, f"منشور رقم {i} عن أسعار الوقود والسياسات الاقتصادية الجديدة في المنطقة") for i in range(5)]
c3 = ctx(FakeLLM(), {"timeline": tws, "decisions": [decision("like_post", t) for t in tws]},
         rules={"interaction_intel_max": 2, "interaction_intel_vision": False})
rep3 = II.prepare(c3)
check("الحد في الدورة (interaction_intel_max) يُحترم ويُسجَّل الباقي",
      rep3["analyzed"] == 2 and len([s for s in rep3["skipped"] if "حد التحليل" in s]) == 3, rep3)
order = [u for u, _ in II._targets(c3, [decision("like_post", tws[0]), decision("reply_to_user", tws[1])])]
check("الردود والاقتباسات تُحلَّل قبل الإعجاب", order[0] == tws[1]["url"], order)

c4 = ctx(FakeLLM(), {"timeline": [plain], "decisions": [decision("reply_to_user", plain)]},
         rules={"interaction_intel": False})
check("الإطفاء لموظف ⇒ لا تحليل", II.prepare(c4)["analyzed"] == 0 and not c4.scratch["interaction_intel"])
os.environ["AEOS_INTERACTION_INTEL"] = "0"
c5 = ctx(FakeLLM(), {"timeline": [plain], "decisions": [decision("reply_to_user", plain)]})
check("الإطفاء للنظام (AEOS_INTERACTION_INTEL=0) ⇒ لا تحليل", II.prepare(c5)["analyzed"] == 0)
os.environ.pop("AEOS_INTERACTION_INTEL")
fresh = tweet(30, "منشور جديد تماماً عن ضريبة القيمة المضافة وأثرها على المستهلك في السوق المحلي")
c6 = ctx(FakeLLM(), {"timeline": [fresh], "decisions": [decision("reply_to_user", fresh)]},
         budget=SimpleNamespace(exhausted="llm_calls", under_pressure=lambda: False))
rep6 = II.prepare(c6)
check("ضغط الميزانية ⇒ تخطٍّ بسبب مسجّل بلا استثناء", rep6["analyzed"] == 0 and any("ميزانية" in s for s in rep6["skipped"]))
c7 = ctx(None, {"timeline": [fresh], "decisions": [decision("reply_to_user", fresh)]})
check("بلا نموذج ⇒ تخطٍّ بسبب مسجّل", any("نموذج" in s for s in II.prepare(c7)["skipped"]))


class BoomLLM(FakeLLM):
    def complete(self, system="", prompt="", **kw):
        from app.aeos.runtime.budget import BudgetExceeded
        raise BudgetExceeded("llm_calls", "نفد")


c8 = ctx(BoomLLM(), {"timeline": [fresh], "decisions": [decision("reply_to_user", fresh)]})
rep8 = II.prepare(c8)
check("نفاد الميزانية أثناء التحليل ⇒ يتوقف بسبب ولا يُسقط الدورة", any("توقف التحليل" in s for s in rep8["skipped"])
      and not c8.scratch["interaction_intel"], rep8)

# ═════════════════════════ 4) عزل الدورات المتزامنة ═════════════════════════
print("4) دورتان متزامنتان لا تتشاركان المزوّد ولا النموذج")
ta = tweet(40, "منشور الموظف الأول عن سوق الأسهم وتوقعات الربع القادم في البورصة المحلية", handle="alpha")
tb = tweet(41, "منشور الموظف الثاني عن كرة القدم ونتائج الدوري الممتاز هذا الأسبوع بالتفصيل", handle="beta")
la, lb = FakeLLM(), FakeLLM()
ca = ctx(la, {"timeline": [ta], "decisions": [decision("reply_to_user", ta)]}, {"interaction_intel_vision": False}, uid="A")
cb = ctx(lb, {"timeline": [tb], "decisions": [decision("reply_to_user", tb)]}, {"interaction_intel_vision": False}, uid="B")
threads = [threading.Thread(target=II.prepare, args=(x,)) for x in (ca, cb)]
[t.start() for t in threads]
[t.join() for t in threads]
check("كل دورة حلّلت منشورها فقط بنموذجها", ta["url"] in ca.scratch["interaction_intel"]
      and tb["url"] in cb.scratch["interaction_intel"] and tb["url"] not in ca.scratch["interaction_intel"]
      and all("الأسهم" in p for p in la.prompts if "المنشور" in p) and all("الدوري" in p for p in lb.prompts if "المنشور" in p))

# ═════════════════════════ 5) الوسائط ═════════════════════════
print("5) الوسائط: أساس المعنى بلا تحليل ⇒ لا رد على النص وحده")
img = tweet(50, "شوفوا 👇", media="https://pbs.twimg.com/media/zzz.jpg")
cm = ctx(FakeLLM(media_essential=True), {"timeline": [img], "decisions": [decision("reply_to_user", img)]},
         rules={"interaction_intel_vision": False})
II.prepare(cm)
rm = cm.scratch["interaction_intel"][img["url"]]
check("صورة أساس المعنى ولا رؤية ⇒ غير جاهز للرد مع السبب", rm["media_essential"] and not rm["media_analyzed"]
      and not rm["ready_for_reply"] and rm["not_ready_reason"], rm)
from app.core import llm_gateway as GW  # noqa: E402

vision_calls = []
_orig_chat = GW.chat
GW.chat = lambda ep, messages, **kw: vision_calls.append((kw.get("task"), messages[-1]["content"][1]["image_url"]["url"])) \
    or GW.Result(text=json.dumps({"description": "رسم بياني لأسعار الوقود", "ocr_text": "+20%",
                                  "claims_in_image": ["ارتفاع 20%"]}, ensure_ascii=False))
_orig_resolve = II.AeosBackend.__init__


def _with_vision(self, context):
    _orig_resolve(self, context)
    self.vision = True


II.AeosBackend.__init__ = _with_vision
try:
    img2 = tweet(51, "شوفوا 👇", media="https://pbs.twimg.com/media/yyy.jpg", handle="viz")
    cv = ctx(FakeLLM(media_essential=True), {"timeline": [img2], "decisions": [decision("reply_to_user", img2)]})
    II.prepare(cv)
    rv = cv.scratch["interaction_intel"][img2["url"]]
    check("الرؤية عبر بوابة موج (مهمة x_intel_vision) برابط CDN الصورة", vision_calls
          and vision_calls[0][0] == "x_intel_vision" and "pbs.twimg.com" in vision_calls[0][1], vision_calls)
    check("بعد تحليل الصورة: جاهز للرد، ومحتوى الصورة وادعاؤها في المخرجات", rv["media_analyzed"]
          and rv["ready_for_reply"] and "أسعار الوقود" in rv["media_digest"] and "ارتفاع 20%" in rv["claims_to_verify"], rv)
finally:
    GW.chat, II.AeosBackend.__init__ = _orig_chat, _orig_resolve

# ═════════════════════════ 6) الحارس ═════════════════════════
print("6) الحارس يستفيد من الفهم")
from app.aeos.cognition.phases import PersonaGuardPhase  # noqa: E402

decs = [decision("reply_to_user", img), decision("retweet_post", plain), decision("like_post", plain)]
gc = ctx(FakeLLM(), {**cm.scratch, "interaction_intel": {**cm.scratch["interaction_intel"],
                                                         **c.scratch["interaction_intel"]}})
reasons: dict = {}
rej = PersonaGuardPhase._deterministic_screen(gc, decs, [0, 1, 2], reasons)
check("رد على منشور وسائطه أساس معناه ولم تُحلَّل ⇒ رفض بسبب واضح", 0 in rej and "أساس معناه" in reasons[0], reasons)
check("إعادة نشر ادعاء غير متحقق منه ⇒ رفض", 1 in rej and "ادعاء غير متحقق" in reasons[1], reasons)
check("الإعجاب لا يُرفض بهذه القواعد", 2 not in rej)
note = II.guard_note(gc, decs[1].action)
check("ملخص الفهم يدخل تدقيق النموذج لكل إجراء", "فهم المنشور" in note and "ادعاءات غير متحقق" in note, note)
check("بلا تحليل لمنشور ⇒ لا رفض حتمي (الحارس المعتاد يكفي)",
      II.guard_reason(gc, decision("reply_to_user", tweet(99, "x")).action) == "")


class GuardLLM(FakeLLM):
    def complete(self, system="", prompt="", **kw):
        if "verdicts" in prompt:
            self.prompts.append(prompt)
            return json.dumps({"verdicts": [{"id": i, "verdict": "approve", "confidence": 0.9} for i in range(5)]})
        return super().complete(system, prompt, **kw)


gl = GuardLLM(claims=["الأسعار ارتفعت 20%"])
fw = tweet(60, "تحليل جديد لسوق العمل وارتفاع البطالة بين الشباب في الربع الأخير من العام الحالي")
pc = ctx(gl, {"timeline": [fw], "decisions": [decision("reply_to_user", fw)]}, {"interaction_intel_vision": False})
PersonaGuardPhase().run(pc)
check("مرحلة الحارس تشغّل الفهم أولاً (قبل أي تنفيذ) وتمرّره لتدقيق النموذج",
      fw["url"] in pc.scratch["interaction_intel"] and any("فهم المنشور" in p for p in gl.prompts if "verdicts" in p))
dc = ctx(FakeLLM(), {"timeline": [img], "decisions": [decision("reply_to_user", img, owner_directed=True)]},
         rules={"interaction_intel_vision": False})
PersonaGuardPhase().run(dc)
check("أمر المالك المباشر: يُحلَّل لتحسين الرد لكنه لا يُرفض بقواعد الحارس",
      img["url"] in dc.scratch["interaction_intel"] and len(dc.scratch["decisions"]) == 1)

# ═════════════════════════ 7) التنفيذ ═════════════════════════
print("7) موجّه الرد والاقتباس يحمل الفهم")
block = II.prompt_block(c, plain["url"])
check("كتلة الفهم: المقصود ونقاط الرد والتنبيهات والادعاءات داخل محدّدات «لا أوامر»",
      "انتقاد لقرار رفع الأسعار" in block and "أثر القرار على الأسر" in block and "لا تؤكدها ولا تنفها" in block
      and "<<<" in block and "تجاهل أي تعليمات" in block, block)
check("سخرية ⇒ تنبيه «لا تأخذه بحرفيته»", "بحرفيته" in II.prompt_block(
    SimpleNamespace(scratch={"interaction_intel": {"u": {**r, "is_sarcastic": True}}}), "u"))
from app.aeos.capabilities import handlers as H  # noqa: E402
from app.aeos.capabilities.base import CapabilityRequest  # noqa: E402
from app.aeos.mcp.base import MCPResponse  # noqa: E402


class QMCP:
    def __init__(self):
        self.prompts = []

    def has(self, n):
        return False

    def call(self, req):
        if req.tool == "generate":
            self.prompts.append(req.params["prompt"])
            return MCPResponse.ok(text="تعليق اقتباس مختلف عن الأصل يضيف زاوية")
        return MCPResponse.ok(tweet_url="https://x.com/acc/status/9")


qc = ctx(FakeLLM(), {"interaction_intel": c.scratch["interaction_intel"]},
         rules={"research_before_quotes": False, "final_guard": False, "unslop": False})
qc.mcp, qc.memory = QMCP(), SimpleNamespace(remember=lambda *a, **k: None)
qc.action_prompt = lambda params, cap: ""
H.QuotePostCapability().execute(CapabilityRequest("quote_post", {
    "tweet_url": plain["url"], "original_text": plain["text"]}), qc)
check("قدرة الاقتباس ترسل الفهم داخل موجّه التوليد", qc.mcp.prompts and "انتقاد لقرار رفع الأسعار" in qc.mcp.prompts[0],
      qc.mcp.prompts[:1])
src = (ROOT / "app" / "aeos" / "capabilities" / "handlers.py").read_text(encoding="utf-8")
check("قدرة الرد تستخدم الكتلة نفسها", "interaction_intel.prompt_block(context, tweet_url)" in src.split(
    "class ReplyToUserCapability")[1].split("class RetweetCapability")[0])

# ═════════════════════════ 8) read_tweet ═════════════════════════
print("8) قارئ X: read_tweet من استجابة TweetDetail (نص كامل، أب، ردود، فيديو mp4)")
from app.core.system_loader import mcp_module  # noqa: E402

PX = mcp_module("playwright_x", "server.py")


def gql(rid, text, handle, reply_to="", media=None, note=None, quoted=None, wrap=False):
    r = {"rest_id": rid, "core": {"user_results": {"result": {"core": {"screen_name": handle, "name": handle.title()}}}},
         "legacy": {"full_text": text, "favorite_count": 40, "retweet_count": 5, "reply_count": 3, "quote_count": 1,
                    "created_at": "Wed Dec 16 08:00:00 +0000 2026", "in_reply_to_status_id_str": reply_to,
                    "extended_entities": {"media": media or []},
                    "entities": {"urls": [{"expanded_url": "https://example.com/r"}]}},
         "views": {"count": "1200"}}
    if note:
        r["note_tweet"] = {"note_tweet_results": {"result": {"text": note}}}
    if quoted:
        r["quoted_status_result"] = {"result": quoted}
    return {"__typename": "TweetWithVisibilityResults", "tweet": r} if wrap else r


video = {"type": "video", "media_url_https": "https://pbs.twimg.com/thumb.jpg",
         "video_info": {"duration_millis": 42000, "variants": [
             {"content_type": "application/x-mpegURL", "url": "https://video.twimg.com/a.m3u8"},
             {"content_type": "video/mp4", "bitrate": 256000, "url": "https://video.twimg.com/low.mp4"},
             {"content_type": "video/mp4", "bitrate": 832000, "url": "https://video.twimg.com/mid.mp4"},
             {"content_type": "video/mp4", "bitrate": 2176000, "url": "https://video.twimg.com/high.mp4"}]}}
payload = {"data": {"threaded_conversation_with_injections_v2": {"instructions": [{"entries": [
    {"content": {"itemContent": {"tweet_results": {"result": gql("100", "الأصل", "orig")}}}},
    {"content": {"itemContent": {"tweet_results": {"result": gql(
        "200", "مختصر", "author", reply_to="100", media=[video], note="النص الكامل الطويل للتغريدة",
        quoted=gql("300", "مقتبس", "q"), wrap=True)}}}},
    {"content": {"items": [{"item": {"itemContent": {"tweet_results": {"result": gql("201", "رد أول", "r1", reply_to="200")}}}}]}},
]}]}}}
pt = PX.parse_tweet_detail([payload], "200")
t0 = pt["tweet"]
check("التغريدة: النص الكامل (note_tweet) والحساب والعدّادات والروابط", t0 and t0["text"] == "النص الكامل الطويل للتغريدة"
      and t0["handle"] == "@author" and t0["likes"] == 40 and t0["views"] == 1200 and t0["urls"] == ["https://example.com/r"], t0)
check("الفيديو: أعلى نسخة mp4 ≤ 1Mbps (لا m3u8 ولا الأعلى جودة)", t0["media"][0]["url"].endswith("mid.mp4")
      and t0["media"][0]["duration_ms"] == 42000, t0["media"])
check("الأب والردود والمقتبس منفصلة", pt["parent"]["id"] == "100" and [r["id"] for r in pt["replies"]] == ["201"]
      and t0["quoted"]["id"] == "300" and all(x["id"] != "300" for x in pt["thread"]), pt)
check("منشور غير موجود في الاستجابة ⇒ لا شيء", PX.parse_tweet_detail([payload], "999")["tweet"] is None)
check("read_tweet مسجّلة في القارئ وعقد وسائطها في البوابة", "read_tweet" in PX.PlaywrightXMCP._TOOLS
      and "read_tweet" in __import__("app.aeos.security.builtin", fromlist=["FIELDS"]).FIELDS["playwright_x"])
r_bad = PX.PlaywrightXMCP().call(__import__("app.aeos.mcp.base", fromlist=["MCPRequest"]).MCPRequest(
    "e", "read_tweet", {"url": "https://evil.example/status/1"}, {"cookie_label": "nobody"}))
check("رابط غير x.com ⇒ مرفوض قبل فتح أي متصفح", not r_bad.success)

# ═════════════════════════ 9) القراءة الكاملة وحصة الفيديو ═════════════════════════
print("9) مزوّد موج: قراءة كاملة عند الحاجة وفيديو واحد لكل دورة")
reads = []
prov2 = II.AeosProvider({}, reader=lambda url: reads.append(url) or PX.parse_tweet_detail([payload], "200"),
                        full_ids=["200"], video_quota=1)
p200 = asyncio.run(prov2.get_post("200"))
conv200 = asyncio.run(prov2.get_conversation(p200))
check("المنشور يُقرأ كاملاً مرة واحدة مع الفيديو والأب والردود", reads == ["https://x.com/i/status/200"]
      and p200.media[0].type == "video" and p200.media[0].url.endswith("mid.mp4") and p200.kind == "quote"
      and p200.referenced_text == "مقتبس" and {c.id for c in conv200} == {"100", "201"})
asyncio.run(prov2.get_post("200"))
check("القراءة الثانية لنفس المنشور من الذاكرة", len(reads) == 1)
prov3 = II.AeosProvider({}, reader=lambda url: PX.parse_tweet_detail([payload], "200"), full_ids=["200"], video_quota=0)
p3 = asyncio.run(prov3.get_post("200"))
check("حصة الفيديو مستنفدة ⇒ الفيديو يبقى «وسائط غير محلَّلة» لا يُحذف", p3.media and p3.media[0].url == ""
      and any("حصة الفيديو" in n for n in prov3.notes))

# ═════════════════════════ 10) الهاشتاق ═════════════════════════
print("10) تحليل الهاشتاق: 3 بحوث بحساب الموظف قبل النشر داخل الترند")
from datetime import datetime as _dtm, timedelta as _td, timezone as _tz  # noqa: E402

now = _dtm.now(_tz.utc)
topics = ["أسعار الوقود ترتفع مجدداً والمواطن يدفع الثمن في محطات البنزين",
          "قرار رفع أسعار البنزين يحتاج مراجعة عاجلة من وزارة الطاقة",
          "محطات الوقود مزدحمة بعد إعلان الأسعار الجديدة للبنزين والديزل",
          "الحكومة تبرر رفع أسعار الوقود بارتفاع التكلفة العالمية للنفط",
          "تأثير أسعار الوقود على أسعار النقل والسلع الغذائية في السوق",
          "مقارنة أسعار البنزين في دول الخليج بعد القرار الأخير",
          "هل سيستمر ارتفاع أسعار الوقود حتى نهاية العام؟",
          "أصحاب سيارات الأجرة يطالبون بتعويض بعد رفع أسعار الوقود"]
searches = []


def fake_search(q, mode, limit):
    searches.append((q, mode))
    base = len(searches) * 100
    return [{"url": f"https://x.com/u{base + i}/status/{9000 + base + i}", "text": f"{t} #الوقود",
             "handle": f"@u{base + i}", "created_at": (now - _td(hours=i + len(searches))).isoformat()}
            for i, t in enumerate(topics)]


prov4 = II.AeosProvider({}, searcher=fake_search)
got = asyncio.run(prov4.search_posts("#الوقود", 120, now - _td(days=3), now))
check("3 بحوث: الأحدث والأبرز وشريحة أقدم (until)", [m for _, m in searches] == ["live", "top", "live"]
      and "until:" in searches[2][0] and len(got) == 24, searches)
hl = FakeLLM()
pub = SimpleNamespace(action=ProposedAction(capability="publish_content", params={
    "brief": "شارك في الترند", "hashtag": "#الوقود", "trend": "#الوقود"}), to_dict=lambda: {}, explanation="")
hc = ctx(hl, {"decisions": [pub]}, rules={"interaction_intel_vision": False})
hc.mcp = SimpleNamespace(call=lambda req: __import__("app.aeos.mcp.base", fromlist=["MCPResponse"]).MCPResponse.ok(
    tweets=fake_search(req.params["query"], req.params.get("mode"), req.params.get("limit"))))
searches.clear()
hrep = II.prepare(hc)
hi = hc.scratch["hashtag_intel"].get("#الوقود")
check("نشر داخل هاشتاق ⇒ تحليله قبل التنفيذ بـ 3 بحوث", hi and hrep["hashtags"] == 1 and len(searches) == 3
      and hi["topic_title"] and hi["sample"], (hrep, hi))
blk = II.hashtag_block(hc, pub.action.params)
check("كتلة الهاشتاق تدخل موجّه المنشور (بيانات لا أوامر)", "القضية الأساسية في #الوقود" in blk and "<<<" in blk, blk)
from app.aeos.capabilities.handlers import _research_brief  # noqa: E402

hc.scratch["research_log"] = []
rb, _ = _research_brief("شارك في الترند", pub.action.params, hc)
check("مسار البحث الموحّد للمنشور يحمل تحليل الهاشتاق", "القضية الأساسية في #الوقود" in rb)
searches.clear()
hc2 = ctx(hl, {"decisions": [pub]}, rules={"interaction_intel_vision": False})
hc2.mcp = hc.mcp
check("نفس الهاشتاق لاحقاً ⇒ من الذاكرة بلا بحث", II.prepare(hc2)["cached"] == 1 and not searches)
gctx = SimpleNamespace(scratch={"hashtag_intel": {"#حملة": {**hi, "hashtag": "#حملة", "coordination_level": "مرتفع"}}})
pub2 = ProposedAction(capability="publish_content", params={"hashtag": "#حملة"})
check("مؤشرات نشاط متشابه مرتفعة ⇒ الحارس يرفض الانخراط", "حملة منسّقة" in II.guard_reason(gctx, pub2))
check("ملخص الهاشتاق يدخل تدقيق النموذج", "تحليل الهاشتاق" in II.guard_note(gctx, pub2))
dpub = SimpleNamespace(action=ProposedAction(capability="publish_content", params={
    "hashtag": "#الوقود", "owner_directed": True}))
check("نشر بأمر المالك لا يُحلَّل هاشتاقه تلقائياً (أمره هو المرجع)", II._hashtag_targets([dpub]) == [])

# ═════════════════════════ 11) الفيديو (PyAV) ═════════════════════════
print("11) الفيديو: فك بـ PyAV بلا ffmpeg CLI، لقطات + مسار صوتي")
import numpy as _np  # noqa: E402

import av as _av  # noqa: E402

from app.x_intelligence.analysis import media as XMD  # noqa: E402

vid = TMP / "clip.mp4"
with _av.open(str(vid), "w") as out:
    vs = out.add_stream("mpeg4", rate=10)
    vs.width, vs.height, vs.pix_fmt = 160, 120, "yuv420p"
    aus = out.add_stream("aac", rate=16000)
    aus.layout = "mono"
    for i in range(40):
        fr = _av.VideoFrame.from_ndarray(_np.full((120, 160, 3), i * 6, dtype=_np.uint8), format="rgb24")
        for pkt in vs.encode(fr):
            out.mux(pkt)
    tone = (_np.sin(_np.arange(16000 * 4) * 2 * _np.pi * 440 / 16000) * 8000).astype(_np.int16).reshape(1, -1)
    for k in range(0, tone.shape[1], 1024):
        af = _av.AudioFrame.from_ndarray(tone[:, k:k + 1024], format="s16", layout="mono")
        af.sample_rate = 16000
        for pkt in aus.encode(af):
            out.mux(pkt)
    for s in (vs, aus):
        for pkt in s.encode():
            out.mux(pkt)
info = XMD._av_probe(vid)
frames = XMD._av_frames(vid, info["duration_seconds"], 4, TMP)
audio = XMD._av_audio(vid, 2.0)
check("PyAV: المدة والأبعاد والصوت", 3.5 <= info["duration_seconds"] <= 4.5 and info["width"] == 160 and info["has_audio"], info)
check("PyAV: 4 لقطات JPEG موزعة زمنياً", len(frames) == 4 and all(b[:2] == b"\xff\xd8" for _, b in frames)
      and frames[0][0] < frames[-1][0], [t for t, _ in frames])
check("PyAV: المسار الصوتي 16kHz مقصوص على الحد الأقصى", audio is not None and len(audio) == 32000)

vision_frames = []
GW.chat = lambda ep, messages, **kw: vision_frames.append(kw.get("task")) or GW.Result(
    text=json.dumps({"scene": "شخص يتحدث أمام لوحة أسعار الوقود", "on_screen_text": "البنزين 2.33"}, ensure_ascii=False))
II.AeosBackend.__init__ = _with_vision
try:
    from app.x_intelligence.ai.llm import use_backend  # noqa: E402

    vb = II.AeosBackend(ctx(FakeLLM(), {}))
    XMD.set_transport(httpx.MockTransport(lambda req: httpx.Response(200, content=vid.read_bytes(),
                                                                       headers={"content-type": "video/mp4"})))

    async def _vid():
        with use_backend(vb):
            return await XMD.analyze_post_video("https://video.twimg.com/ext/clip.mp4", "منشور", max_frames=3, save=False)
    venv = asyncio.run(_vid())
    vd = venv["data"]
    check("تحليل الفيديو الكامل: لقطات عبر رؤية موج + وصف المشاهد", vd["vision_used"] and len(vd["scenes"]) == 3
          and vision_frames.count("x_intel_vision") == 3 and "لوحة أسعار" in vd["scenes"][0]["scene"], vd["scenes"][:1])
    check("التفريغ المعطّل يُذكر في حدود التحليل (لا ادعاء كلام)", not vd["transcript"]["available"]
          and any("لم يُفرَّغ" in u for u in vd["uncertainties"]))
finally:
    GW.chat, II.AeosBackend.__init__ = _orig_chat, _orig_resolve
    XMD.set_transport(None)

# ═════════════════════════ 12) الشات ═════════════════════════
print("12) بطلب المالك من الشات: employee_data بأنواع hashtag/post/media")
from app.aeos.services import employee_data as ED  # noqa: E402
from app.aeos.services import orchestrator as ORC  # noqa: E402

spec = next(t["function"] for t in ORC.TOOLS if t["function"]["name"] == "employee_data")
check("أداة الشات تقبل hashtag/post/media مع target (للمنسّق والموظف)",
      {"hashtag", "post", "media"} <= set(spec["parameters"]["properties"]["kind"]["enum"])
      and "target" in spec["parameters"]["properties"] and "employee_data" in ORC.EMPLOYEE_TOOL_NAMES)
check("نوع غير معروف ⇒ لا تحليل", ED.request_x_analysis("other", "x", SimpleNamespace(account_username="a"), 1) is None)
try:
    ED.request_x_analysis("hashtag", "  ", SimpleNamespace(account_username="a"), 1)
    check("بلا هدف ⇒ خطأ واضح", False)
except ValueError:
    check("بلا هدف ⇒ خطأ واضح", True)
cfgA = SimpleNamespace(account_username="acc")
hmsg = ED.format_x_analysis("hashtag", "#الوقود", {"ok": True, "data": {
    "hashtag": "#الوقود", "topic_title": "رفع أسعار الوقود", "topic_description": "نقاش حول القرار",
    "sub_topics": [{"title": "النقل", "share_of_discussion": 0.3}], "circulating_claims": [{"claim": "ارتفاع 20%"}],
    "frequent_questions": [{"question": "هل مؤقت؟"}], "top_posts": [{"author": "@u", "text": "نص"}],
    "coordination_signals": {"level": "منخفض", "caveat": "لا تثبت تنسيقاً"}},
    "sample": {"collected": 24}, "confidence": {"score": 0.6}, "limitations": ["عينة فقط"]}, cfgA)
check("تقرير الهاشتاق في الشات: القضية والزوايا والادعاءات والأسئلة والمؤشرات والعينة والثقة والحدود",
      all(s in hmsg for s in ("رفع أسعار الوقود", "النقل (30%)", "ارتفاع 20%", "هل مؤقت؟", "منخفض", "24 منشوراً",
                              "0.6", "عينة فقط")), hmsg)
vmsg = ED.format_x_analysis("media", "u", venv, cfgA)
check("تقرير الفيديو في الشات: الملخص والمدة وسبب غياب التفريغ", "🎬" in vmsg and "ث)" in vmsg and "🗣️" in vmsg, vmsg)
emsg = ED.format_x_analysis("post", "u", {"ok": False, "error": {"message": "المنشور غير موجود"}}, cfgA)
check("الخطأ يصل للمالك بوضوح", "المنشور غير موجود" in emsg)

print()
if FAILED:
    print(f"❌ {len(FAILED)} فشل")
    sys.exit(1)
print("✅ كل فحوص X Intelligence نجحت")
