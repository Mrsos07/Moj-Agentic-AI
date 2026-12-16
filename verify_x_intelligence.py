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

print()
if FAILED:
    print(f"❌ {len(FAILED)} فشل")
    sys.exit(1)
print("✅ كل فحوص X Intelligence نجحت")
