"""
verify_aeos_efficiency.py — اختبارات قبول خطة تقليل زمن دورة AEOS وتكلفتها (2026-12-16).

بلا شبكة ولا X ولا قاعدة بيانات: كائنات وهمية وموصلات محاكاة تمنع أي نشر حقيقي.
الأقسام تتبع الدفعات: §1 صحة القرار والتنفيذ (A1-A3, M1-M3, S1-S3).

    .\\venv\\Scripts\\python.exe verify_aeos_efficiency.py
"""
from __future__ import annotations

import json
import os
import sys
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


from app.aeos.capabilities.base import CapabilityResult  # noqa: E402
from app.aeos.employee.models import EmployeeConfig, Goal, Persona  # noqa: E402
from app.aeos.mcp.base import MCPResponse  # noqa: E402


def make_cfg(**kw):
    cfg = EmployeeConfig(id=kw.pop("id", "emp1"), user_id=1, platform="x", account_username="acc",
                         persona=Persona(display_name="t", interests=["الاقتصاد"]), **kw)
    return cfg


class FakeLLM:
    available = True

    def __init__(self, replies=None, fail=False):
        self.replies = list(replies or [])
        self.fail = fail
        self.calls = 0

    def complete(self, system="", prompt="", **kw):
        self.calls += 1
        if self.fail:
            raise RuntimeError("provider down")
        return self.replies.pop(0) if self.replies else ""

    def complete_json(self, system="", prompt="", **kw):
        raw = self.complete(system, prompt)
        try:
            return json.loads(raw)
        except Exception:  # noqa: BLE001
            return {}


def ctx(cfg=None, llm=None, fail_closed=False, mcp=None, payload=None, budget=None):
    cfg = cfg or make_cfg()
    return SimpleNamespace(
        config=cfg, llm=llm, scratch={}, fail_closed=fail_closed, mcp=mcp, budget=budget,
        event=SimpleNamespace(payload=payload or {}, type=SimpleNamespace(value="scheduler")),
        persona_prompt=lambda: "persona", emit_progress=lambda *a, **k: None)


# ═════════════════════════ A1 ═════════════════════════
print("A1) تقدّم الأهداف من القياس فقط")
from app.aeos.cognition.phases import EvaluatePhase  # noqa: E402
from app.aeos.employee import goal_progress as GP, strategy  # noqa: E402

cfg = make_cfg(goals=[Goal(id="gpost", description="انشر منشورات يومية", metric="posts", target=10),
                      Goal(id="gfol", description="نمو الجمهور والمتابعين", metric="followers", target=100),
                      Goal(id="geng", description="رفع التفاعل", metric="engagement", target=50)])
c = ctx(cfg)
c.scratch["execution_results"] = [{"action_id": "c1:1", "capability": "like_post", "success": True,
                                   "status": "succeeded", "output": {"tweet_url": "https://x.com/a/status/1"}}]
EvaluatePhase().run(c)
check("إعجاب ناجح لا يرفع هدف النشر ولا نمو الجمهور", all(g.progress == 0.0 for g in cfg.goals),
      [(g.id, g.progress) for g in cfg.goals])
check("التقييم يفصل التنفيذ والجودة والأثر", {"execution", "quality", "impact"} <= set(c.scratch["evaluation"]))
url = "https://x.com/acc/status/99"
c.scratch["execution_results"] = [{"action_id": "c2:1", "capability": "publish_content", "success": True,
                                   "status": "succeeded", "output": {"tweet_url": url}}]
strategy.record_published(cfg, url=url, text="t", pillar="", format_id="")
EvaluatePhase().run(c)
check("منشور ناجح بلا قياس: يبقى قيد الانتظار ولا تقدّم", cfg.goals[0].progress == 0.0
      and c.scratch["evaluation"]["impact"]["pending"] >= 1, c.scratch["evaluation"]["impact"])
strategy.update_metrics(cfg, [{"url": url, "likes": 10, "replies": 2}])
EvaluatePhase().run(c)
p1, e1 = cfg.goals[0].progress, cfg.goals[2].progress
strategy.update_metrics(cfg, [{"url": url, "likes": 10, "replies": 2}])
c.scratch["execution_results"] = []
EvaluatePhase().run(c)
check("وصول القياس يرفع هدف النشر (1/10) والتفاعل حسب الأرقام", p1 == 0.1 and e1 > 0, (p1, e1))
check("وصول القياس مرتين لا يضاعف التقدم", cfg.goals[0].progress == p1 and cfg.goals[2].progress == e1,
      (cfg.goals[0].progress, cfg.goals[2].progress))
check("نمو الجمهور لا يُنسب لأي فعل", cfg.goals[1].progress == 0.0)

# ═════════════════════════ A2 ═════════════════════════
print("A2) الحارس المغلق: لا تمرير بلا حكم صالح")
from app.aeos.cognition.phases import PersonaGuardPhase  # noqa: E402

PG = PersonaGuardPhase
cases = {
    "نص تالف": "this is not json",
    "{}": "{}",
    "حكم جزئي": json.dumps({"verdicts": [{"id": 0, "verdict": "approve", "confidence": 0.9}]}),
    "متناقض": json.dumps({"verdicts": [{"id": 0, "verdict": "approve", "confidence": 0.9},
                                        {"id": 0, "verdict": "reject", "confidence": 0.9},
                                        {"id": 1, "verdict": "approve", "confidence": 0.9}]}),
    "ثقة غير صالحة": json.dumps({"verdicts": [{"id": 0, "verdict": "approve", "confidence": 7},
                                               {"id": 1, "verdict": "approve", "confidence": 0.9}]}),
    "حكم مجهول": json.dumps({"verdicts": [{"id": 0, "verdict": "maybe", "confidence": 0.9},
                                           {"id": 1, "verdict": "approve", "confidence": 0.9}]}),
}
expect = {"نص تالف": {0, 1}, "{}": {0, 1}, "حكم جزئي": {1}, "متناقض": {0}, "ثقة غير صالحة": {0},
          "حكم مجهول": {0}}
for label, raw in cases.items():
    reasons: dict = {}
    rej = PG._parse_verdicts(raw, {0, 1}, 0.6, reasons, fail_closed=True)
    check(f"[مغلق] {label} ⇒ الإجراء المتأثر وحده مرفوض بسبب", rej == expect[label]
          and all("الفشل مغلق" in reasons[i] for i in rej), (rej, reasons))
    legacy_expect = {0} if label == "متناقض" else set()     # السلوك القديم حرفياً: أي «reject» يُطبَّق
    check(f"[قديم] {label} ⇒ كما كان تماماً", PG._parse_verdicts(raw, {0, 1}, 0.6, {}) == legacy_expect)
ok_raw = json.dumps({"verdicts": [{"id": 0, "verdict": "approve", "confidence": 0.9},
                                  {"id": 1, "verdict": "reject", "confidence": 0.8, "reason": "خارج التخصص"}]})
check("[مغلق] حكم كامل صالح: الموافقة تمرّ والرفض يُطبَّق", PG._parse_verdicts(ok_raw, {0, 1}, 0.6, {}, True) == {1})
from app.aeos.skills.base import ProposedAction  # noqa: E402

dec = lambda cap="like_post": SimpleNamespace(action=ProposedAction(capability=cap, params={  # noqa: E731
    "tweet_url": "https://x.com/u/status/5", "original_text": "نص اقتصادي عادي"}), to_dict=lambda: {},
    explanation="")
gc = ctx(llm=None, fail_closed=True)
gc.config.business_rules = {}
gc.scratch["decisions"] = [dec()]
PersonaGuardPhase().run(gc)
check("[مغلق] غياب المزوّد ⇒ تعذّر تدقيق لا موافقة", not any(d.action.capability == "like_post"
                                                          for d in gc.scratch["decisions"]), gc.scratch.get("guard_report"))

# ═════════════════════════ A3 ═════════════════════════
print("A3) فحص النص النهائي قبل الإرسال")
from app.aeos.cognition import final_guard as FG  # noqa: E402

approve = json.dumps({"verdict": "approve", "confidence": 0.9, "reason": ""})
llm = FakeLLM([approve, approve, approve])
fc = ctx(llm=llm, fail_closed=True)
v1 = FG.check(fc, "publish_content", "نص المنشور الأول عن الاقتصاد", "", "")
v2 = FG.check(fc, "publish_content", "نص المنشور الأول عن الاقتصاد", "", "")
check("الحكم يُعاد استخدامه لنفس البصمة فقط (نداء واحد)", v1 == v2 == (FG.OK, "") and llm.calls == 1, llm.calls)
FG.check(fc, "publish_content", "نص معدّل بعد التصحيح", "", "")
check("تغيير النص يبطل الحكم السابق", llm.calls == 2)
FG.check(fc, "reply_to_user", "نص المنشور الأول عن الاقتصاد", "https://x.com/o/status/2", "")
check("تغيير الوجهة يبطل الحكم السابق", llm.calls == 3)
fc2 = ctx(llm=FakeLLM(["garbage"]), fail_closed=True)
check("[مغلق] حكم نهائي تالف ⇒ رفض", FG.check(fc2, "publish_content", "نص", "", "")[0] == FG.REJECT)
fc3 = ctx(llm=FakeLLM(fail=True), fail_closed=True)
check("[مغلق] تعطل المزوّد ⇒ رفض لا موافقة", FG.check(fc3, "publish_content", "نص", "", "")[0] == FG.REJECT)
fc4 = ctx(llm=FakeLLM([approve]), budget=SimpleNamespace(exhausted="llm_calls"))
verdict, why = FG.check(fc4, "publish_content", "نص", "", "")
check("نفاد الميزانية ⇒ تأجيل بسبب مسجّل", verdict == FG.DEFER and "ميزانية" in why, (verdict, why))
fc5 = ctx(llm=FakeLLM([]), fail_closed=True, payload={"directed_topic": "x"})
check("أمر المالك المباشر معفى كحارس المقترح", FG.check(fc5, "publish_content", "نص", "", "")[0] == FG.OK)

# ── التكامل: القدرة لا ترسل إن رفض الفحص النهائي ──
from app.aeos.capabilities import handlers as H  # noqa: E402
from app.aeos.capabilities.base import CapabilityRequest  # noqa: E402


class RecMCP:
    def __init__(self):
        self.calls = []

    def call(self, req):
        self.calls.append(req.tool)
        return MCPResponse.ok(tweet_url="https://x.com/acc/status/1")

    def has(self, name):
        return False


reject = json.dumps({"verdict": "reject", "confidence": 0.95, "reason": "رقم مختلق"})
rm = RecMCP()
ic = ctx(llm=FakeLLM([reject]), fail_closed=True, mcp=rm)
ic.memory = SimpleNamespace(remember=lambda *a, **k: None)
res = H.ReplyToUserCapability().execute(CapabilityRequest("reply_to_user", {
    "tweet_url": "https://x.com/o/status/3", "reply_text": "رد جاهز فيه رقم 97% مختلق"}), ic)
check("رفض الفحص النهائي ⇒ لا استدعاء لأداة الكتابة", not res.success and "reply" not in rm.calls, (res, rm.calls))
dc = ctx(llm=FakeLLM([]), mcp=RecMCP(), budget=SimpleNamespace(exhausted="cost"))
dc.memory = ic.memory
res = H.ReplyToUserCapability().execute(CapabilityRequest("reply_to_user", {
    "tweet_url": "https://x.com/o/status/3", "reply_text": "رد جاهز"}), dc)
check("تأجيل الميزانية ⇒ نتيجة مؤجلة (deferred) بلا أثر", not res.success and res.output.get("deferred")
      and not dc.mcp.calls, res)

# ═════════════════════════ M1-M3 ═════════════════════════
print("M1-M3) أدوات MCP: أدوار صريحة، تحقق المخطط، ذاكرة لا تخزّن الفشل، الجاهزية")
from app.aeos.employee import tool_use as TU  # noqa: E402
from app.aeos.mcp import employee_mcp as EM  # noqa: E402
from app.aeos.mcp.servers import external_mcp as X  # noqa: E402

manifests = [json.loads((ROOT / "system" / "mcps" / n / "mcp.json").read_text(encoding="utf-8"))
             for n in ("nawah_clone", "nawah_brief", "tavily", "trendsmcp")]
_orig_list, _orig_em = X.list_configs, EM.list_for
X.list_configs = lambda enabled_only=False: [dict(m) for m in manifests]
EM.list_for = lambda eid: []
try:
    avail = TU.available(make_cfg())
    names = {(t["server"], t["tool"]) for t in avail}
    check("البحث العام لا يختار nawah_clone.score ولا nawah_brief.brief",
          ("ext_nawah_clone", "score") not in names and ("ext_nawah_brief", "brief") not in names, names)
    check("tavily_search وtavily_extract متاحان بدوريهما", {("ext_tavily", "tavily_search"), ("ext_tavily", "tavily_extract")} <= names)
    check("خادم بلا أدوات مسموحة (trendsmcp) غير معروض", not any(s == "ext_trendsmcp" for s, _ in names))
    planned = TU.planned(make_cfg(), "research") + TU.planned(make_cfg(), "observe")
    check("الأدوات ذات الدور المعلن لا تدخل الخطة التلقائية", not any(
        p["server"] in ("ext_nawah_clone", "ext_nawah_brief", "ext_trendsmcp") for p in planned), planned)
finally:
    X.list_configs, EM.list_for = _orig_list, _orig_em
trends = X.ExternalMCPServer(manifests[3])
check("M3: health() = لا أدوات مسموحة ⇒ غير جاهز", trends.health() is False and trends.allowed == [])
check("M3: الاستدعاء المباشر لأداة غير مسموحة مرفوض بلا طلب",
      not trends.call(SimpleNamespace(tool="trends___get_top_trends", params={"type": "all"})).success)
score_spec = next(t for t in manifests[0]["tools"] if t["name"] == "score")
check("score بلا clone وtext ⇒ لا يصح الاستدعاء", TU.valid_args(score_spec, {"text": "x"}) != "")
check("التحقق من الأنواع قبل الاتصال", TU.valid_args(score_spec, {"clone": 5, "text": "x"}) != "")
check("score بمعاملاته الكاملة صالح", TU.valid_args(score_spec, {"clone": "a", "text": "x"}) == "")


class FlakyMCP:
    def __init__(self, spec):
        self.n = 0
        self.ok = False
        self.srv = SimpleNamespace(cfg={"tools": [spec]})

    def has(self, name):
        return True

    def get(self, name):
        return self.srv

    def call(self, req):
        self.n += 1
        return MCPResponse.ok(text="نتيجة حديثة") if self.ok else MCPResponse.fail("down")


search_spec = {"name": "search", "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}},
                                                 "required": ["query"]}}
fm = FlakyMCP(search_spec)
mc = ctx(mcp=fm)
entry = {"server": "ext_srv", "tool": "search", "arg": "query", "label": "srv", "role": "search"}
TU._cache.clear()
TU._backoff.clear()
clock = [1000.0]
_orig_now = TU._now
TU._now = lambda: clock[0]
try:
    first = TU._call(mc, entry, "موضوع")
    second = TU._call(mc, entry, "موضوع")
    check("الفشل لا يُخزَّن كنجاح، والتراجع يمنع تكرار الطلب فوراً", first == second == "" and fm.n == 1, fm.n)
    fm.ok = True
    clock[0] += 61
    third = TU._call(mc, entry, "موضوع")
    check("بعد تعافي المزوّد وانقضاء التراجع: نتيجة جديدة لا يحجبها الفشل القديم", third == "نتيجة حديثة" and fm.n == 2)
    TU._call(mc, entry, "موضوع")
    check("النجاح يُخزَّن (لا طلب مكرر)", fm.n == 2)
    planned_entry = {"server": "ext_srv", "tool": "search", "args": {}, "topic_arg": "query", "label": "srv"}
    TU._call_planned(mc, planned_entry, "موضوع")
    check("_call و_call_planned يتشاركان الذاكرة نفسها", fm.n == 2, fm.n)
    check("كل استدعاء مسجّل بحالة الذاكرة", [r["cache"] for r in mc.scratch["tool_call_log"]]
          == ["error", "backoff", "miss", "hit", "hit"], mc.scratch.get("tool_call_log"))
finally:
    TU._now = _orig_now

# ═════════════════════════ S1 ═════════════════════════
print("S1) مسار البحث الموحّد وإعادة استخدام الموجز")
from app.aeos.employee import research as R  # noqa: E402
from app.aeos.skills import builtin as B  # noqa: E402

calls = []
_orig_gather, _orig_sources = R.gather, R.sources_for
R.gather = lambda context, q, material="": calls.append(q) or [{"source": "web", "title": "t", "url": "https://a", "snippet": "حقيقة"}]
allowed_sources = ["search"]
R.sources_for = lambda context: list(allowed_sources)
try:
    sc = ctx(cfg=make_cfg())
    sc.config.business_rules = {}
    R.augment_brief("brief", "أسعار النفط اليوم", sc)
    R.augment_brief("brief", "أسعار النفط اليوم", sc)
    check("موجز كافٍ في الدورة نفسها ⇒ لا بحث مكرر", len(calls) == 1, calls)
    sc2 = ctx(cfg=sc.config)
    R.augment_brief("brief", "أسعار النفط اليوم", sc2)
    check("موجز موثّق حديث من دورة سابقة ⇒ يُعاد استخدامه", len(calls) == 1 and sc2.scratch["research_log"][-1].get("reused") == "cache")
    sc.config.runtime_state.flags["research_cache"][R._norm("أسعار النفط اليوم")]["at"] -= 10 ** 6
    R.augment_brief("brief", "أسعار النفط اليوم", ctx(cfg=sc.config))
    check("موجز قديم منتهي الصلاحية ⇒ بحث جديد", len(calls) == 2)
    out = R.augment_brief("brief", "حدث تاريخي", ctx(cfg=sc.config),
                          evidence=[{"source": "wikipedia", "title": "1990", "snippet": "حدث موثق"}])
    check("أدلة موثّقة مرفقة ⇒ لا بحث ولا تكرار في الموجز", len(calls) == 2 and out == "brief")
    allowed_sources.clear()
    pc = ctx(cfg=sc.config)
    out = R.augment_brief("brief", "أسعار النفط اليوم", pc)
    check("سحب إذن الأداة بعد الجمع ⇒ لا إعادة استخدام لنتائجها ولا طلب جديد",
          out == "brief" and len(calls) == 2 and pc.scratch["research_log"][-1]["items"] == 0)
finally:
    R.gather = _orig_gather
viral = B.research_params({"source": "x_trend", "title": "ترند", "summary": "عينات"})
check("الموضوع الانتشاري يحمل research_query", viral.get("research_query") == "ترند")
check("خبر بعنوان فقط ⇒ يتطلب دليلاً", B.research_params({"source": "news", "title": "خبر", "summary": ""}).get("require_evidence"))
R.gather = lambda context, q, material="": []
allowed_sources[:] = ["search"]
try:
    dc = ctx(cfg=make_cfg())
    dc.config.business_rules = {}
    _, why = H._research_brief("brief", {"research_query": "خبر بلا مصدر", "require_evidence": True}, dc)
    check("خبر بلا دليل كافٍ ⇒ تأجيل تلقائي بسبب", "لا دليل" in why, why)
finally:
    R.gather, R.sources_for = _orig_gather, _orig_sources
for skill_dir in ("viral_content_creator", "daily_content_creator", "trend_participation", "on_this_day"):
    src = (ROOT / "system" / "skills" / skill_dir / "skill.py").read_text(encoding="utf-8")
    check(f"{skill_dir} يمرّ بمسار البحث الموحّد (research_params)", "research_params(" in src)

# ═════════════════════════ S2 ═════════════════════════
print("S2) SkillRegistry: لا تكرار")
from app.aeos.skills import registry as SR  # noqa: E402


class Sk:
    def __init__(self, name, prio=0, always=False):
        self.name, self.claim_priority, self.always_on = name, prio, always


reg = SR.SkillRegistry()
for s in (Sk("a", 10), Sk("b", 50), Sk("dir", 100, True)):
    reg.register(s)
SR.SKILL_ALIASES["old_a"] = "a"
try:
    got = [s.name for s in reg.resolve(["a", "a", "old_a", "dir", "b"])]
    check("اسم مكرر أو قديم+جديد ⇒ استدعاء واحد، always_on مرة، وترتيب claim_priority",
          got == ["dir", "b", "a"], got)
finally:
    SR.SKILL_ALIASES.pop("old_a", None)

# ═════════════════════════ S3 ═════════════════════════
print("S3) إعادة التفعيل تحترم ما عطّله المالك")
from app.aeos import bootstrap as BS  # noqa: E402


class Repo:
    def __init__(self):
        self.cfg = None

    def get_by_account(self, platform, account):
        return self.cfg

    def save(self, cfg):
        self.cfg = cfg
        return cfg


plat = object.__new__(BS.AEOSPlatform)
plat._repo, plat._llm = Repo(), None
_orig_x = __import__("app.aeos.services.identity_store", fromlist=["load_x_profile"])
_orig_load = _orig_x.load_x_profile
_orig_x.load_x_profile = lambda eid: {}
try:
    plat.toggle_agent(platform="x", account_username="acc1", enabled=False, user_id=1)
    created = list(plat._repo.cfg.installed_skills)
    check("الإنشاء يطبّق الافتراضيات", set(BS.BASELINE_SKILLS) <= set(created))
    keep = [s for s in created if s != "swipe_file"]
    plat.toggle_agent(platform="x", account_username="acc1", enabled=False, user_id=1,
                      installed_skills=keep, mcp_servers=[s for s in plat._repo.cfg.mcp_servers if s != "news"])
    check("تعطيل مهارة اختيارية نافذ فوراً", "swipe_file" not in plat._repo.cfg.installed_skills)
    for _ in range(2):   # إعادة تفعيل ثم «إعادة تشغيل» (تحميل جديد) ثم تفعيل
        plat.toggle_agent(platform="x", account_username="acc1", enabled=False, user_id=1)
    cfg_after = plat._repo.cfg
    check("تعطيل المهارة يبقى بعد إعادة التفعيل مرتين", "swipe_file" not in cfg_after.installed_skills,
          cfg_after.installed_skills)
    check("فصل أداة اختيارية يبقى بعد إعادة التفعيل", "news" not in cfg_after.mcp_servers, cfg_after.mcp_servers)
    check("الخوادم الأساسية لا تُفصل", {"x", "playwright_x", "content", "memory"} <= set(cfg_after.mcp_servers))
    plat.toggle_agent(platform="x", account_username="acc1", enabled=False, user_id=1, installed_skills=[])
    check("القائمة الفارغة عمداً ≠ غير محددة: كل الاختياري معطّل", plat._repo.cfg.installed_skills == [],
          plat._repo.cfg.installed_skills)
    plat.toggle_agent(platform="x", account_username="acc1", enabled=False, user_id=1,
                      installed_skills=["swipe_file"])
    check("إعادة تمكين مهارة صراحةً تلغي تعطيلها", "swipe_file" in plat._repo.cfg.installed_skills
          and "swipe_file" not in plat._repo.cfg.business_rules.get("skills_opt_out", []))
    legacy = make_cfg(id="old", installed_skills=["daily_content_creator"], mcp_servers=["x"])
    plat._repo.cfg = legacy
    plat.toggle_agent(platform="x", account_username="old", enabled=False, user_id=1)
    check("موظف قديم بلا تعطيل صريح يحصل على الافتراضيات (عدا مركّبة اختار منها قناة بعينها)",
          set(BS.BASELINE_SKILLS) - {"content_creator"} <= set(legacy.installed_skills)
          and "content_creator" not in legacy.installed_skills, legacy.installed_skills)
    snap = (list(legacy.installed_skills), list(legacy.mcp_servers), dict(legacy.business_rules))
    plat.toggle_agent(platform="x", account_username="old", enabled=False, user_id=1)
    check("تفعيل مرتين ⇒ نفس الإعدادات (آمن عند التكرار)",
          snap == (list(legacy.installed_skills), list(legacy.mcp_servers), dict(legacy.business_rules)))
finally:
    _orig_x.load_x_profile = _orig_load

# ═════════════════════════ B2 ═════════════════════════
print("B2) مسار الدورة وإعادة الاستخدام (AEOS_CYCLE_PROFILE=v2)")
from datetime import datetime, timezone  # noqa: E402

from app.aeos.cognition import route as RT  # noqa: E402
from app.aeos.cognition.cycle import CognitiveCycle  # noqa: E402


class WS:
    def __init__(self, snap=None):
        self.snap = snap

    def read_text(self, path):
        return json.dumps(self.snap) if self.snap else ""


def snap(mentions=None):
    return {"fetched_at": datetime.now(timezone.utc).isoformat(),
            "scratch": {"timeline": [{"text": "t"}], "mentions": mentions or [],
                        "trend_intel": {"best": {"name": "#ترند"}}}, "observations": {}}


def v2_ctx(counters=None, payload=None, snapshot=None, etype="scheduler", rules=None):
    cfg = make_cfg()
    cfg.business_rules = {"cycle_profile": "v2", "daily_post_target": 1, **(rules or {})}
    cfg.runtime_state.counters = counters or {}
    strategy.update_metrics(cfg, [])                         # آخر قراءة أداء الآن ⇒ القياس غير مستحق
    c = ctx(cfg, payload=payload)
    c.event = SimpleNamespace(payload=payload or {}, type=SimpleNamespace(value=etype), source="scheduler")
    c.workspace = WS(snapshot)
    c.cycle_id = "c-test"
    return c


full = {"posts_today": 1, "replies_today": 6, "retweets_today": 4, "likes_today": 12, "follows_today": 3,
        "quotes_today": 2, "bookmarks_today": 4}
check("الملف الافتراضي legacy (لا تغيير سلوك بلا تفعيل صريح)", RT.profile(make_cfg()) == "legacy"
      and os.getenv("AEOS_CYCLE_PROFILE") is None)
r = RT.choose(v2_ctx(full, snapshot=snap()))
check("فحص دوري بلا جديد ⇒ مسار سريع بسبب مسجّل", r["route"] == "fast" and r["reason"], r)
r = RT.choose(v2_ctx({"posts_today": 0}, snapshot=snap()))
check("حصص متبقية ⇒ اعتيادي مع سبب تجاوز السريع", r["route"] == "normal" and "حصص يومية متبقية" in r["fast_blocked_by"], r)
r = RT.choose(v2_ctx(full, snapshot=snap(mentions=[{"handle": "u"}])))
check("منشنات في اللقطة ⇒ لا سريع (المنشن لا يُتجاهل)", r["route"] == "normal", r)
r = RT.choose(v2_ctx(full, snapshot=None))
check("لا لقطة صالحة ⇒ لا سريع (لا يُتخطى رصد مستحق)", r["route"] == "normal", r)
c_due = v2_ctx(full, snapshot=snap())
c_due.config.runtime_state.flags["post_performance"]["last_metrics_read"] = "2000-01-01T00:00:00+00:00"
check("قياس مستحق ⇒ لا سريع", RT.choose(c_due)["route"] == "normal")
r = RT.choose(v2_ctx(full, payload={"directed_topic": "ارتفع التضخم 7%"}, snapshot=snap(), etype="manual"))
check("أمر بادعاء رقمي ⇒ معمّق", r["route"] == "deep", r)
r = RT.choose(v2_ctx(full, payload={"directed_topic": "انشر عن الاقتصاد"}, snapshot=snap(), etype="manual"))
check("أمر مباشر ⇒ اعتيادي (يبقى الأمر صالحاً)", r["route"] == "normal", r)


order: list = []


class Ph:
    def __init__(self, name, fail=False, always=False):
        self.name, self.fail, self.always_run, self.ran = name, fail, always, 0

    def run(self, context):
        self.ran += 1
        order.append(self.name)
        if self.fail:
            raise RuntimeError("neo4j down")


names = ["observe", "topic_intel", "performance", "emotion", "analyze", "think", "strategy", "prioritize",
         "plan", "decide", "guard", "execute", "evaluate", "learn", "critique", "graph_memory", "support", "save"]
phs = {n: Ph(n, fail=(n == "graph_memory"), always=(n == "save")) for n in names}
fc = v2_ctx(full, snapshot=snap())
rep = CognitiveCycle(list(phs.values())).run(fc)
check("السريع يتخطى الرصد المكلف/التفكير/النقد مع السبب", all(
    n in rep["phase_skips"] and "مسار سريع" in rep["phase_skips"][n] for n in RT.FAST_SKIP), rep["phase_skips"])
check("السريع لا يتخطى التخطيط والقرار والتنفيذ والحفظ", all(phs[n].ran for n in
      ("plan", "decide", "execute", "evaluate", "learn", "save")))
check("التقرير يحمل المسار والملف ومجموعات المراحل (12)", rep["route"]["route"] == "fast" and rep["profile"] == "v2"
      and len({v for v in __import__("app.aeos.cognition.cycle", fromlist=["PHASE_GROUPS"]).PHASE_GROUPS.values()}) == 12)
phs = {n: Ph(n, fail=(n == "graph_memory"), always=(n == "save")) for n in names}
order.clear()
nc = v2_ctx({"posts_today": 0}, snapshot=snap())
rep = CognitiveCycle(list(phs.values())).run(nc)
check("v2: ترتيب الأهداف قبل الاستراتيجية", order.index("prioritize") < order.index("strategy"))
check("تعطل Neo4j (graph_memory) لا يمنع الحفظ", "graph_memory" in rep["phase_errors"] and order[-1] == "save")
lc = v2_ctx({"posts_today": 0}, snapshot=snap())
lc.config.business_rules["cycle_profile"] = "legacy"
order.clear()
rep = CognitiveCycle(list(phs.values())).run(lc)
check("legacy: الترتيب الأصلي ولا مسار", order.index("strategy") < order.index("prioritize") and rep["route"] is None)

# ── المسار السريع لا يستدعي specialty_trends عند استعادة اللقطة، وtrend_intel يصل للمهارة في v2 فقط ──
from app.aeos.cognition.phases import ObservePhase, ThinkPhase, EmotionPhase  # noqa: E402
from app.aeos.employee import tool_use as TU2  # noqa: E402


def observe_ctx(profile_name, route_name):
    c = v2_ctx(full, snapshot=snap())
    c.config.business_rules["cycle_profile"] = profile_name
    c.scratch["route"] = {"route": route_name}
    c.memory = SimpleNamespace(recall_all=lambda *a, **k: {}, recall=lambda *a, **k: [])
    return c


st_calls = []
_orig_st = TU2.specialty_trends
TU2.specialty_trends = lambda context: st_calls.append(1) or []
try:
    oc = observe_ctx("v2", "fast")
    ObservePhase().run(oc)
    check("السريع: استعادة اللقطة دون ترندات التخصص", not st_calls and oc.scratch.get("timeline"))
    check("v2: trend_intel يُستعاد مع اللقطة فيصل للمهارة", (oc.scratch.get("trend_intel") or {}).get("best"))
    oc = observe_ctx("legacy", "normal")
    ObservePhase().run(oc)
    check("legacy: لا تغيير (trend_intel لا يُستعاد، ترندات التخصص تعمل)", "trend_intel" not in oc.scratch and st_calls)
finally:
    TU2.specialty_trends = _orig_st

tl = FakeLLM(["thought"])
tc = v2_ctx({"posts_today": 0})
tc.llm = tl
tc.top_goal_description = lambda: "هدف"
ThinkPhase().run(tc)
check("v2: التفكير بلا نداء نموذج (لم يدخل أي قرار)", tl.calls == 0 and tc.scratch["thought"])

# ── الحالة السلوكية: إعادة استخدام عبر نسخ مراحل جديدة، وإعادة التحليل عند تغيّر الحقائق ──


class Graph:
    available = True

    def __init__(self):
        self.facts = ["الجمهور طلب أمثلة عملية"]

    def search_facts(self, eid, queries, limit=12):
        return list(self.facts)


g = Graph()
emo_json = json.dumps({"mood": "متفائل", "tone_adjustment": "أبسط", "behavior_rules": ["ابدأ بمثال"],
                       "avoid": [], "based_on": [1], "evidence": "طلب الجمهور"})
el = FakeLLM([emo_json, emo_json, emo_json])
ecfg = make_cfg()
ecfg.business_rules = {"cycle_profile": "v2"}


def ectx():
    c = ctx(ecfg, llm=el)
    return c


EmotionPhase(g).run(ectx())
EmotionPhase(g).run(ectx())
check("حقائق ثابتة ⇒ الحالة تُعاد من حالة الموظف رغم إنشاء المرحلة من جديد", el.calls == 1, el.calls)
g.facts = ["الجمهور انزعج من الإطالة"]
EmotionPhase(g).run(ectx())
check("تغيّر الحقائق ⇒ إعادة التحليل", el.calls == 2)
bad = FakeLLM(["not json", emo_json])
bcfg = make_cfg()
bcfg.business_rules = {"cycle_profile": "v2"}
EmotionPhase(g).run(ctx(bcfg, llm=bad))
check("فشل التحليل لا يُحفظ كحالة صالحة", "emotion_cache" not in bcfg.runtime_state.flags)
EmotionPhase(g).run(ctx(bcfg, llm=bad))
check("…فتُعاد المحاولة في الدورة التالية", bad.calls == 2 and bcfg.runtime_state.flags.get("emotion_cache"))

# ── النقد التكيفي: القواعد أولاً ──
from app.aeos.cognition import critique as CR  # noqa: E402

cc = v2_ctx({"posts_today": 0})
cc.config.runtime_state.cycles_completed = 3
cc.config.runtime_state.flags["recurring_issues"] = {"x": 1}
f_none = {"issues": [{"key": "x"}], "published_count": 0}
check("لا مشكلة جديدة ولا ناتج علني ولا عينة ⇒ القواعد تكفي", CR.llm_gate(cc, f_none) != "")
check("مشكلة جديدة ⇒ النموذج", CR.llm_gate(cc, {"issues": [{"key": "new"}], "published_count": 0}) == "")
check("منشور هذه الدورة ⇒ النموذج", CR.llm_gate(cc, {"issues": [], "published_count": 1}) == "")
cc.config.runtime_state.cycles_completed = 5
check("عينة دورية ⇒ النموذج", CR.llm_gate(cc, f_none) == "")
cc.config.business_rules["cycle_profile"] = "legacy"
cc.config.runtime_state.cycles_completed = 3
check("legacy: النقد بالنموذج دائماً كما كان", CR.llm_gate(cc, f_none) == "")

# ── ترندات التخصص: إعادة استخدام عند تطابق المدخلات، وforce_fresh يتجاوزها ──
sl = FakeLLM([json.dumps({"topics": [{"topic": "النفط", "x_query": "أسعار النفط", "why": "الآن", "evidence": []}]})] * 3)
scfg = make_cfg()
scfg.business_rules = {"cycle_profile": "v2"}
_orig_planned = TU2.planned
TU2.planned = lambda cfg, phase: []


def sctx(payload=None):
    c = ctx(scfg, llm=sl, payload=payload)
    c.scratch["mcp_signals"] = [{"text": "1) النفط، 2) الذهب"}]
    return c


try:
    TU2.specialty_trends(sctx())
    TU2.specialty_trends(sctx())
    check("نفس التخصص والإشارات ⇒ لا نداء نموذج جديد", sl.calls == 1, sl.calls)
    TU2.specialty_trends(sctx({"force_fresh": True}))
    check("force_fresh يتجاوز الذاكرة", sl.calls == 2)
    at = scfg.runtime_state.flags["specialty_trends_cache"]["at"]
    scfg.runtime_state.flags["specialty_trends_cache"]["at"] = at - 4000
    TU2.specialty_trends(sctx())
    check("انتهاء الصلاحية ⇒ اختيار جديد (القراءة لا تمدّد الصلاحية)", sl.calls == 3)
finally:
    TU2.planned = _orig_planned

# ═════════════════════════ B3 ═════════════════════════
print("B3) تنظيم MCP: لقطة واحدة، ذاكرة معزولة، أدلة بلا تكرار، توقف عند الكفاية")
from app.aeos.employee import research as R3, tool_use as TU3  # noqa: E402
from app.aeos.mcp import employee_mcp as EM3  # noqa: E402
from app.aeos.mcp.servers import external_mcp as X3  # noqa: E402

reads = []
_o_list, _o_em = X3.list_configs, EM3.list_for
X3.list_configs = lambda enabled_only=False: reads.append(1) or [dict(m) for m in manifests]
EM3.list_for = lambda eid: []
try:
    scfg3 = make_cfg()
    TU3.available(scfg3)
    TU3.briefing(scfg3)
    TU3.planned(scfg3, "research")
    TU3.planned(scfg3, "observe")
    check("لقطة واحدة للأدوات في الدورة (قراءة كتالوج واحدة لكل المستهلكين)", len(reads) == 1, len(reads))
    scfg3.business_rules["tools_opt_out"] = ["ext_tavily"]
    after = TU3.available(scfg3)
    check("تغيّر الفصل يبطل اللقطة فوراً", len(reads) == 2 and not any(t["server"] == "ext_tavily" for t in after))
finally:
    X3.list_configs, EM3.list_for = _o_list, _o_em

n3 = [0]


class KeyMCP:
    def __init__(self, cfg):
        self.srv = SimpleNamespace(cfg=cfg)

    def has(self, n):
        return True

    def get(self, n):
        return self.srv

    def call(self, req):
        n3[0] += 1
        return MCPResponse.ok(text=f"نتيجة {req.employee_id}")


tav = dict(manifests[2])
TU3._cache.clear()
TU3._backoff.clear()
e3 = {"server": "ext_tavily", "tool": "tavily_search", "arg": "query", "label": "tav", "role": "search"}
c_a = ctx(cfg=make_cfg(id="A"), mcp=KeyMCP(tav))
c_b = ctx(cfg=make_cfg(id="B"), mcp=KeyMCP(tav))
ra, rb = TU3._call(c_a, e3, "النفط"), TU3._call(c_b, e3, "النفط")
check("موظفان بنفس الطلب ⇒ نتيجتان معزولتان (لا تسرّب)", ra != rb and n3[0] == 2, (ra, rb))
tav2 = dict(tav, allowed_tools=["tavily_search"])
TU3._call(ctx(cfg=c_a.config, mcp=KeyMCP(tav2)), e3, "النفط")
check("تغيّر إعداد المزوّد/قائمته البيضاء يبطل النتيجة المخزّنة", n3[0] == 3)
TU3._call(ctx(cfg=c_a.config, mcp=KeyMCP(tav2)), e3, "النفط")
check("الطلب المطابق بعدها من الذاكرة", n3[0] == 3)
log = c_a.scratch["tool_call_log"][0]
check("سجل الاستدعاء بلا معاملات ولا مفاتيح ولا محتوى", set(log) <= {"tool", "role", "cache", "ms", "chars", "reason"}, log)

ev = [{"source": "a", "title": "ارتفاع أسعار النفط اليوم بقوة", "url": "https://www.reuters.com/x/1/"},
      {"source": "b", "title": "x", "url": "https://reuters.com/x/1"},
      {"source": "c", "title": "ارتفاع أسعار النفط اليوم بقوة", "url": "https://copy.example/y"},
      {"source": "d", "title": "خبر آخر مختلف تماماً عن الذهب", "url": "https://bbc.com/z"}]
dd = R3.dedupe_evidence(ev)
check("الرابط المطبَّع نفسه (www/مسار) ⇒ دليل واحد", sum(1 for i in dd if "reuters" in i["url"]) == 1)
check("قصة منقولة بالعنوان نفسه لا تُعدّ تأكيداً مستقلاً", not any("copy.example" in i["url"] for i in dd))
check("عدّ المصادر المستقلة بالنطاق", R3.independent_sources(dd) == 2, R3.independent_sources(dd))


class SearchMCP:
    def __init__(self, results):
        self.results, self.calls = results, []

    def has(self, n):
        return n == "search"

    def call(self, req):
        self.calls.append(req.tool)
        return MCPResponse.ok(provider="tavily", results=self.results)


four = [{"title": f"عنوان رقم {i} مختلف", "url": f"https://site{i}.com/a", "snippet": "حقيقة"} for i in range(4)]
mcp3 = SearchMCP(four)
g_ctx = ctx(cfg=make_cfg(), mcp=mcp3)
g_ctx.config.business_rules = {"cycle_profile": "v2"}
tu_calls = []
_o_tg, _o_src = TU3.gather, R3.sources_for
TU3.gather = lambda context, q, material="", skip_search_hosts=(), search=True: tu_calls.append(search) or []
R3.sources_for = lambda context: ["search"]
try:
    items = R3.gather(g_ctx, "النفط")
    check("أدلة كافية من البحث الأساسي ⇒ لا بحث ثانٍ عبر MCP لنفس الغرض (قارئ الرابط فقط)",
          tu_calls == [False] and len(items) == 4 and g_ctx.scratch["research_decisions"][0]["decision"] == "stopped_after_primary")
    for it in items:
        assert it.get("fetched_at"), it
    check("كل دليل يحمل وقت جلبه ورابطه", all(i.get("fetched_at") and i.get("url") for i in items))
    tu_calls.clear()
    lg = ctx(cfg=make_cfg(), mcp=SearchMCP(four))
    R3.gather(lg, "النفط")
    check("legacy: التوقف عند الكفاية غير مفعّل (مصادر MCP كما كانت)", tu_calls == [True], tu_calls)
    one_domain = [{"title": f"عنوان {i} عن الحدث", "url": f"https://same.com/{i}", "snippet": "س"} for i in range(4)]
    d_ctx = ctx(cfg=make_cfg(), mcp=SearchMCP(one_domain))
    d_ctx.config.business_rules = {}
    d_ctx.scratch["route"] = {"route": "deep"}
    tu_calls.clear()
    brief, why = H._research_brief("brief", {"research_query": "ارتفع التضخم 7%"}, d_ctx)
    check("معمّق بمصدر مستقل واحد ⇒ بحث إضافي ضمن الميزانية ثم حذف الادعاء غير المؤكد",
          tu_calls == [True] and not why and "لا تذكر أي رقم" in brief and
          d_ctx.scratch["research_decisions"][-1]["decision"] == "claims_removed", (tu_calls, why))
    d2 = ctx(cfg=make_cfg(), mcp=SearchMCP(one_domain))
    d2.config.business_rules = {}
    d2.scratch["route"] = {"route": "deep"}
    _, why = H._research_brief("brief", {"research_query": "خبر عاجل", "require_evidence": True}, d2)
    check("معمّق + خبر يتطلب دليلاً ⇒ تأجيل (لا اختلاق)", "مصدرين مستقلين" in why, why)
finally:
    TU3.gather, R3.sources_for = _o_tg, _o_src

# ═════════════════════════ B4 ═════════════════════════
print("B4) دمج المهارات: 8 مهارات وظيفية، القنوات تحفظ أسماءها وأولوياتها، والترحيل لا يوسّع الصلاحيات")
from app.aeos.skills import builtin as B4, system_skills as SS4  # noqa: E402
from app.aeos.skills.registry import SkillRegistry as SR4  # noqa: E402
from app.aeos.planner.planner import SkillBasedPlanner  # noqa: E402

loaded = [s.name for s in B4.default_skills()]
employee8 = [n for n in loaded if n != "custom_skills"]
check("8 مهارات وظيفية بالضبط (+ مشغّل المخصّصة خارج العدّ)", len(employee8) == 8 and set(employee8) == {
    "content_creator", "engagement", "directed_actions", "source_research", "content_quoter", "swipe_file",
    "on_this_day", "trend_participation"}, employee8)
reg4 = SR4()
for s in B4.default_skills():
    reg4.register(s)
OLD_BASELINE = ["on_this_day", "daily_content_creator", "community_engager", "timeline_engager",
                "viral_content_creator", "content_quoter", "swipe_file", "directed_engager", "directed_mission"]
old_order = ["directed_engager", "directed_mission", "community_engager", "custom_skills", "trend_participation",
             "content_quoter", "swipe_file", "on_this_day", "daily_content_creator", "viral_content_creator",
             "timeline_engager"]
got_old = [s.name for s in reg4.resolve(OLD_BASELINE)]
check("موظف قديم بالأسماء القديمة ⇒ نفس القنوات ونفس ترتيب الحجز (بلا الأغلفة الثلاثة)", got_old == old_order, got_old)
got_new = [s.name for s in reg4.resolve(list(__import__("app.aeos.bootstrap", fromlist=["x"]).BASELINE_SKILLS))]
check("الأسماء الجديدة ⇒ القنوات نفسها بالترتيب نفسه", got_new == old_order, got_new)
check("اسم قديم + جديد لنفس المهارة ⇒ قناة واحدة لكل اسم",
      [s.name for s in reg4.resolve(["content_creator", "daily_content_creator", "daily_content_creator"])].count(
          "daily_content_creator") == 1)
only_daily = [s.name for s in reg4.resolve(["content_creator"], ["viral_content_creator"])]
check("تعطيل قناة من مهارة مثبّتة يبقى نافذاً", "daily_content_creator" in only_daily
      and "viral_content_creator" not in only_daily, only_daily)
one = [s.name for s in reg4.resolve(["timeline_engager"])]
check("تثبيت قناة واحدة بالاسم القديم ⇒ تلك القناة وحدها (لا توسيع)", "timeline_engager" in one
      and "community_engager" not in one, one)
check("القنوات تحمل أسماءها القديمة ⇒ سجل التعلّم (فعل|مصدر) لا يختلط",
      {"daily_content_creator", "community_engager"} <= set(got_old))

from app.aeos.bootstrap import apply_baseline  # noqa: E402

leg = make_cfg(installed_skills=["daily_content_creator", "community_engager"], mcp_servers=["x"])
apply_baseline(leg)
check("الترحيل/التفعيل لا يضيف المهارة المركّبة فوق اختيار القناة (القناة المتوقفة تبقى متوقفة)",
      "content_creator" not in leg.installed_skills and "engagement" not in leg.installed_skills
      and "viral_content_creator" not in leg.installed_skills, leg.installed_skills)
fresh4 = make_cfg()
apply_baseline(fresh4, newly_created=True)
check("موظف جديد ⇒ الأسماء الجديدة", {"content_creator", "engagement", "directed_actions"} <= set(fresh4.installed_skills))

sys.path.insert(0, str(ROOT / "scripts"))
from migrate_skills import plan_one  # noqa: E402

comp = SS4.composite_map()
new1, _ = plan_one(OLD_BASELINE, [], comp)
check("الترحيل: كل قنوات المهارة مثبّتة ⇒ اسمها الجديد", {"content_creator", "engagement", "directed_actions"} <= set(new1)
      and not any(c in new1 for c in ("daily_content_creator", "community_engager")), new1)
new2, _ = plan_one(new1, [], comp)
check("الترحيل مرتين ⇒ نفس النتيجة (آمن عند التكرار)", new2 == new1)
part, _ = plan_one(["daily_content_creator", "swipe_file"], [], comp)
check("قناة واحدة مثبّتة ⇒ تبقى باسمها القديم (لا تُفعَّل الأخرى)", part == ["daily_content_creator", "swipe_file"], part)
opt, conf = plan_one(["daily_content_creator", "viral_content_creator"], ["viral_content_creator"], comp)
check("قناة معطّلة صراحةً تمنع الدمج", "content_creator" not in opt, opt)
_, conf = plan_one(["content_creator", "daily_content_creator"], [], comp)
check("التعارضات تُسجَّل في التقرير التجريبي", conf, conf)

# ── v2: موضوع واحد لكل فرصة ومنع تكرار المقترح دلالياً ──
from app.aeos.skills.base import ProposedAction as PA4  # noqa: E402

VC = SS4.channel_class("viral_content_creator")
vc_ctx = v2_ctx({"posts_today": 0})
vc_ctx.scratch["content_topic_claimed"] = "قرار أوبك"
check("v2: الانتشارية لا تقترح منشوراً ثانياً بعد اختيار القناة اليومية موضوع الفرصة", VC().propose(vc_ctx) == [])


def pub(q, impact, **extra):
    return PA4(capability="publish_content", params={"brief": f"صياغة {impact}", "research_query": q, **extra},
               expected_impact=impact)


dd_ctx = v2_ctx({"posts_today": 0})
props4 = [pub("قرار أوبك بلس", 0.7), pub("أوبك بلس قرار", 0.8), pub("التضخم في السعودية", 0.6),
          pub("قرار أوبك بلس", 0.9, owner_directed=True)]
kept = SkillBasedPlanner._semantic_dedupe(props4, dd_ctx)
check("نفس الموضوع بصياغتين ⇒ مقترح واحد (الأعلى أثراً)", sum(1 for p in kept if not p.params.get("owner_directed")
      and "أوبك" in p.params["research_query"]) == 1 and any(p.expected_impact == 0.8 for p in kept), kept)
check("موضوعان مختلفان لا يُدمجان، وأمر المالك لا يُمس", any("التضخم" in p.params["research_query"] for p in kept)
      and any(p.params.get("owner_directed") for p in kept))
k2 = SkillBasedPlanner._semantic_dedupe([pub("أوبك", 0.5, run_at="2026-12-17 09:00"),
                                         pub("أوبك", 0.6, run_at="2026-12-17 18:00")], dd_ctx)
check("موعدان صريحان مختلفان لا يُدمجان", len(k2) == 2)

print("B5) الأدوات والتعلّم بشكل صحيح (2026-12-21، مقيس على الإنتاج)")
import tempfile  # noqa: E402
from types import SimpleNamespace as _NS  # noqa: E402

from app.aeos.cognition import learning as L5  # noqa: E402
from app.aeos.cognition import phases as P5  # noqa: E402
from app.aeos.employee import tool_use as TU5  # noqa: E402

_unav = f"{P5.AUDIT_UNAVAILABLE} (لم يُعِد النموذج حكماً) — الفشل مغلق: لا نشر/تفاعل بلا مراجعة"
check("سبب «تعذّر التدقيق» يُميَّز عن رفض المحتوى", P5.is_audit_unavailable(_unav)
      and not P5.is_audit_unavailable("خارج التخصص"))
_cfg5 = _NS(id="emp-b5", business_rules={}, runtime_state=_NS(cycles_completed=3, flags={}))
_recorded = []
_orig_record = L5.record
L5.record = lambda cfg, arm, outcome, reason="": _recorded.append((arm, outcome)) or {"suppressed_until": 0, "reasons": []}
try:
    _ctx5 = _NS(config=_cfg5, scratch={"guard_report": {"rejected_arms": [
        {"arm": "reply_to_user|timeline_engager", "reason": _unav},
        {"arm": "quote_post|content_quoter", "reason": "خارج التخصص"}]}, "execution_results": []})
    L5.record_cycle(_ctx5)
finally:
    L5.record = _orig_record
check("التعلّم: تعذّر التدقيق لا يُسجَّل رفضاً ولا يوقف الذراع، ورفض المحتوى يُسجَّل",
      _recorded == [("quote_post|content_quoter", "rejected")], _recorded)
_crit_called = []
import app.aeos.cognition.critique as C5  # noqa: E402

_orig_bc = C5.build_critique
C5.build_critique = lambda c: _crit_called.append(1) or {"findings": {}, "score": 1}
try:
    _cc = _NS(config=_cfg5, scratch={"guard_report": {"audit_unavailable": 3, "rejected_arms": []},
                                     "execution_results": []}, emit_progress=lambda *a, **k: None)
    P5.CritiquePhase().run(_cc)
finally:
    C5.build_critique = _orig_bc
check("دورة كل رفضها «تعذّر التدقيق» بلا تنفيذ ⇒ لا تقييم ولا درجة ولا دروس دائمة",
      not _crit_called and _cc.scratch["critique"] == {"skipped": "audit_unavailable"})

_trends_cfg = {"slug": "trendsmcp", "tools": [{"name": "trends___get_top_trends"}, {"name": "trends___get_context"},
                                              {"name": "trends___get_growth"}]}
_kp = TU5._known_plan(_trends_cfg)
check("trendsmcp: خطة معروفة بلا نموذج — لوحات السعودية للرصد وget_context (أخبار+X) للبحث بالموضوع",
      _kp and all(p["args"]["country"] == "SA" and p["args"]["limit"] == 10 for p in _kp if p["phase"] == "observe")
      and any(p["phase"] == "research" and p["topic_arg"] == "keyword" and p["args"]["source"] == "News,X" for p in _kp)
      and not any(p["tool"] == "trends___get_growth" for p in _kp), _kp)
check("خادم آخر ⇒ لا خطة معروفة (يبقى التخطيط بالنموذج)", TU5._known_plan({"slug": "x", "tools": [{"name": "lookup"}]}) is None)
_saved_plan_path = TU5._PLAN_PATH
TU5._PLAN_PATH = Path(tempfile.mkdtemp()) / "plans.json"
_probes = []
_orig_probe = TU5._probe_empty
TU5._probe_empty = lambda c, plan: (_probes.append(plan[0]["args"]["type"])
                                    or ([json.dumps({"tool": plan[0]["tool"], **plan[0]["args"]}, ensure_ascii=False)]
                                        if plan[0]["args"]["type"] in ("X (Twitter) Trending", "Google Trends") else []))
try:
    _plan = TU5.usage_plan(_trends_cfg)
finally:
    TU5._probe_empty = _orig_probe
check("لوحات فارغة تُستبعد ويُكتفى بأول لوحتين غير فارغتين (فحص واحدة تلو الأخرى)",
      [p["args"]["type"] for p in _plan if p["phase"] == "observe"] == ["YouTube Trending", "TikTok Trending Hashtags"]
      and _probes == ["X (Twitter) Trending", "Google Trends", "YouTube Trending", "TikTok Trending Hashtags"], (_plan, _probes))
check("أدوات الخطة المحفوظة معروفة للبوابة (قراءة تلقائية داخل الدورة)",
      TU5.plan_tools("trendsmcp") == {"trends___get_top_trends", "trends___get_context"})
from app.aeos.security import gateway as G5  # noqa: E402

check("البوابة: أدوات الخطة تلقائية داخل الدورة، وأداة خارجها لا",
      G5._in_usage_plan(_trends_cfg, "trends___get_context") and not G5._in_usage_plan(_trends_cfg, "trends___get_growth"))
_orig_build = TU5._build_plan
TU5._build_plan = lambda c, avoid=None: None
try:
    _other = {"slug": "otherserver", "tools": [{"name": "lookup"}]}
    _r1 = TU5.usage_plan(_other)
    _built_after = []
    TU5._build_plan = lambda c, avoid=None: _built_after.append(1) or []
    _r2 = TU5.usage_plan(_other)
finally:
    TU5._build_plan = _orig_build
    _stored = TU5._load_plans()
    TU5._PLAN_PATH = _saved_plan_path
check("تعذّر بناء الخطة (النموذج لم يُجب) ⇒ لا تُحفظ خطة فارغة، ولا يُعاد الطلب كل دورة (30 دقيقة)",
      _r1 == [] and _r2 == [] and "otherserver" not in _stored and not _built_after, _stored)

print()
if FAILED:
    print(f"❌ {len(FAILED)} فشل")
    sys.exit(1)
print("✅ كل الاختبارات نجحت")
