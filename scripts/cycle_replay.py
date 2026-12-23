"""إعادة تشغيل مجموعة أحداث ثابتة عبر الدورة الحقيقية (18 مرحلة، المهارات والقدرات والقرار الحقيقية)
بملف legacy ثم v2، باردة ثم دافئة، وقياس العمل المنجز لكل مسار.

معزول تماماً: قاعدة PostgreSQL مؤقتة (تُنشأ وتُحذف)، نموذج لغوي وهمي يعدّ النداءات والرموز، وسجل MCP
وهمي يعيد بيانات ثابتة ويسجّل كل استدعاء — أدوات الكتابة على X **محاكاة** (لا شيء يصل للمنصة)، ولا
مفاتيح ولا شبكة. الزمن «النموذجي» = عدد النداءات × كلفة ثابتة لكل نوع (لا يعكس زمن الشبكة الحقيقي)،
والزمن الفعلي = زمن تنفيذ الكود محلياً. لا تُستنتج منه أرقام تفاعل حقيقية.

    python scripts/cycle_replay.py [--repeat 3] [--out docs/acceptance/aeos_efficiency/replay.json]
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

REPLAY_USER = 1
#: كلفة نموذجية ثابتة لكل نوع استدعاء (ملّي ثانية) — مأخوذة من وسيط زمن المراحل في خط الأساس التاريخي
COST_MS = {"llm": 2500, "x_read": 9000, "x_write": 12000, "search": 1500, "news": 1200, "content": 3000, "other": 300}

TWEETS = [
    {"url": f"https://x.com/econ{i}/status/{1000 + i}", "handle": f"@econ{i}", "author": f"econ{i}",
     "text": t, "likes": 40 + i, "replies": 3, "retweets": 5, "views": 900 + i * 10, "created_at": "2026-12-16T08:00:00Z"}
    for i, t in enumerate([
        "أسعار النفط ترتفع بعد قرار أوبك بلس خفض الإنتاج والأسواق الخليجية تتفاعل",
        "التضخم في السعودية يتراجع إلى 1.9% في نوفمبر حسب الهيئة العامة للإحصاء",
        "صندوق الاستثمارات العامة يعلن شراكة جديدة في قطاع الطاقة المتجددة",
        "البنك المركزي يثبت أسعار الفائدة ويتوقع نمواً أقوى للاقتصاد غير النفطي",
        "سوق الأسهم السعودية يغلق على ارتفاع بقيادة قطاع البنوك والبتروكيماويات",
    ])]
TRENDS = [{"name": "#أوبك_بلس", "posts": "12K", "category": "اقتصاد"}, {"name": "التضخم", "posts": "5K"}]
NEWS = [{"title": "أوبك بلس تمدد خفض الإنتاج", "summary": "قرار جديد يدعم الأسعار", "url": "https://news.example/a",
         "media_url": ""},
        {"title": "نمو الاقتصاد غير النفطي 4%", "summary": "بيانات رسمية", "url": "https://stats.example/b",
         "media_url": ""}]


class Meter:
    def __init__(self):
        self.reset()

    def reset(self):
        self.counts, self.tokens_in, self.tokens_out, self.writes, self.tools = {}, 0, 0, [], {}

    def add(self, kind, tool=""):
        self.counts[kind] = self.counts.get(kind, 0) + 1
        if tool:
            self.tools[tool] = self.tools.get(tool, 0) + 1

    def modeled_ms(self):
        return sum(COST_MS.get(k, 300) * n for k, n in self.counts.items())


M = Meter()
APPROVE = json.dumps({"verdicts": [{"id": i, "verdict": "approve", "confidence": 0.9} for i in range(30)],
                      "verdict": "approve", "confidence": 0.9, "reason": ""})


class CountingLLM:
    available = True
    model = "replay-fake"

    def complete(self, system="", prompt="", **kw):
        M.add("llm")
        M.tokens_in += (len(system or "") + len(prompt or "")) // 4
        M.tokens_out += 120
        return APPROVE if ("verdict" in (prompt or "")) else "ركّز على أخبار الاقتصاد المحلي بزاوية عملية."

    def complete_json(self, system="", prompt="", **kw):
        M.add("llm")
        M.tokens_in += (len(system or "") + len(prompt or "")) // 4
        M.tokens_out += 120
        if "topics" in (system or ""):
            return {"topics": [{"topic": "قرار أوبك بلس", "x_query": "أوبك بلس", "why": "الآن", "evidence": [1]}]}
        if "keywords" in (system or ""):
            return {"keywords": ["أوبك", "التضخم"]}
        return {}


class FakeMCP:
    """سجل MCP وهمي: بيانات ثابتة للقراءة، ونجاح محاكى للكتابة (لا يلمس X)."""

    def __init__(self, search_ok=True):
        self.search_ok = search_ok

    def has(self, name):
        return name in ("x", "playwright_x", "content", "memory", "news", "search", "browser")

    def get(self, name):
        return SimpleNamespace(cfg=None, name=name)

    def call(self, req):
        from app.aeos.mcp.base import MCPResponse

        tool = req.tool.split(".")[-1]
        server = (req.context or {}).get("server", "")
        if tool in ("read_timeline", "read_top_posts", "search_tweets", "read_notifications", "read_user_profile"):
            M.add("x_read", tool)
            return MCPResponse.ok(tweets=[] if tool == "read_notifications" else [dict(t) for t in TWEETS])
        if tool == "read_trends":
            M.add("x_read", tool)
            return MCPResponse.ok(trends=[dict(t) for t in TRENDS])
        if tool == "read_my_posts":
            M.add("x_read", tool)
            return MCPResponse.ok(posts=[])
        if tool in ("post_tweet", "post_thread", "reply", "like", "retweet", "follow", "quote", "bookmark",
                    "schedule_post", "unfollow"):
            assert server in ("x", "") or req.context.get("cookie_label") is not None
            M.add("x_write", tool)
            M.writes.append(tool)
            return MCPResponse.ok(tweet_url=f"https://x.com/sim/status/{len(M.writes)}", simulated=True)
        if tool == "generate":
            M.add("content", tool)
            n = M.counts.get("content", 0)
            return MCPResponse.ok(text=f"قرار أوبك بلس يعني شيئاً واحداً للمستهلك الخليجي: الأسعار لن تهبط قريباً "
                                       f"والميزانيات ستستفيد. السؤال الحقيقي هو كيف تُستثمر الفوائض هذه المرة ({n}).")
        if tool == "web_search":
            M.add("search", tool)
            if not self.search_ok:
                return MCPResponse.fail("provider down")
            return MCPResponse.ok(provider="tavily", results=[
                {"title": f"نتيجة {i} عن {req.params.get('query', '')[:30]}", "url": f"https://src{i}.example/n",
                 "snippet": "حقيقة موثّقة من المصدر"} for i in range(4)])
        if tool in ("fetch_feed", "fetch_news", "google_news"):
            M.add("news", tool)
            return MCPResponse.ok(items=[dict(n) for n in NEWS])
        M.add("other", tool)
        return MCPResponse.ok()


class TmpWorkspace:
    def __init__(self):
        self.root = Path(tempfile.mkdtemp(prefix="replay_ws_"))
        self.employee_id = "replay"

    def read_text(self, rel):
        p = self.root / rel
        return p.read_text(encoding="utf-8") if p.exists() else ""

    def write_text(self, rel, text):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")


def build_cycle(llm):
    """نفس قائمة المراحل التي يبنيها المحرك (``pipeline.build_phases``) — لا قائمة ثانية تُصان هنا."""
    from app.aeos.cognition.cycle import CognitiveCycle
    from app.aeos.cognition.pipeline import build_phases
    from app.aeos.decision.engine import WeightedUtilityDecisionEngine
    from app.aeos.planner.planner import SkillBasedPlanner
    from app.aeos.skills.builtin import default_skills
    from app.aeos.skills.registry import SkillRegistry

    skills = SkillRegistry()
    for sk in default_skills():
        skills.register(sk)
    planner = SkillBasedPlanner(skills, llm)
    return CognitiveCycle(build_phases(planner, WeightedUtilityDecisionEngine(), None))


def instrument() -> None:
    """عدّادات العمل المتكرر: قراءات الذاكرة (الطبقات + الذاكرة طويلة المدى) واستعلامات القاعدة."""
    from sqlalchemy import event

    from app.aeos.memory import agent_memory as AM
    from app.aeos.memory.manager import MemoryManager
    from app.db.database import engine

    def wrap(owner, name, kind):
        orig = getattr(owner, name)
        if getattr(orig, "_metered", False):
            return

        def f(*a, **k):
            M.add(kind, name)
            return orig(*a, **k)
        f._metered = True
        setattr(owner, name, f)

    for n in ("recall", "recall_all", "remember", "store"):
        if hasattr(MemoryManager, n):
            wrap(MemoryManager, n, "memory_read" if n.startswith("recall") else "memory_write")
    for n in ("employee_brief", "list_memories", "search", "recall"):
        if hasattr(AM, n):
            wrap(AM, n, "agent_memory_read")
    for n in ("add", "reinforce"):
        if hasattr(AM, n):
            wrap(AM, n, "agent_memory_write")

    @event.listens_for(engine, "before_cursor_execute")
    def _q(conn, cursor, statement, params, context, executemany):   # noqa: ANN001
        M.add("db_select" if statement.lstrip()[:6].upper() == "SELECT" else "db_write")


SCENARIOS = {
    "scheduled_normal": {"etype": "scheduler", "payload": {}, "counters": {}},
    "scheduled_quiet": {"etype": "scheduler", "payload": {}, "counters": {
        "posts_today": 1, "replies_today": 6, "retweets_today": 4, "likes_today": 12, "follows_today": 3,
        "quotes_today": 2, "bookmarks_today": 4}},
    "directed_link": {"etype": "manual", "payload": {"directed_topic": "انشر عن https://stats.example/b نمو 4%"},
                      "counters": {}},
    "source_down": {"etype": "scheduler", "payload": {}, "counters": {}, "search_ok": False},
}


def make_employee(profile_name, counters):
    from app.aeos.bootstrap import apply_baseline
    from app.aeos.employee.models import EmployeeConfig, Goal, Persona
    from app.aeos.employee.repository import SqlEmployeeRepository

    cfg = EmployeeConfig(id=f"replay-{profile_name}-{time.time_ns()}", user_id=REPLAY_USER, platform="x",
                         account_username="replay_acc", cookie_label="replay_acc",
                         persona=Persona(display_name="محلل", role="محلل اقتصادي", interests=["الاقتصاد", "النفط"],
                                         language="ar", dialect="سعودية"),
                         goals=[Goal(id="g1", description="رفع التفاعل مع الجمهور", metric="engagement", target=100)],
                         business_rules={"cycle_profile": profile_name, "metrics_read_every_minutes": 0,
                                         "generate_images": "off", "stock_media": "off", "llm_decision_review": False})
    apply_baseline(cfg, newly_created=True)
    cfg.runtime_state.counters = dict(counters)
    SqlEmployeeRepository().save(cfg)
    return cfg


def run_once(cfg, workspace, scenario, llm):
    from app.aeos.capabilities.handlers import default_capabilities
    from app.aeos.capabilities.registry import CapabilityRegistry
    from app.aeos.cognition.context import ExecutionContext
    from app.aeos.core.events import Event, EventType
    from app.aeos.memory.manager import MemoryManager

    class ReplayCapabilities(CapabilityRegistry):
        """بلا فحص بوابة الأمن (مُتحقَّق منه مستقلاً في verify_agent_security): الكتابة تصل للسجل الوهمي فقط."""

        def execute(self, request, context):
            return self._caps[request.name].execute(request, context)

    caps = ReplayCapabilities()
    for cap in default_capabilities():
        caps.register(cap)
    ev = Event(EventType(scenario["etype"]), employee_id=cfg.id, payload=dict(scenario["payload"]), source="scheduler")
    ctx = ExecutionContext(config=cfg, event=ev, memory=MemoryManager(), mcp=FakeMCP(scenario.get("search_ok", True)),
                           capabilities=caps, workspace=workspace, llm=llm, cycle_id=f"rp{time.time_ns()}")
    # كل نقطة استعادة «phase» في الإنتاج = كتابة في task_checkpoints + بثّ للواجهة: تُعدّ هنا
    ctx.checkpoint_cb = lambda kind, data: M.add("checkpoint_" + kind)
    from app.aeos.security import gateway

    import tracemalloc

    M.reset()
    tracemalloc.reset_peak()
    t0, c0 = time.perf_counter(), time.process_time()
    with gateway.execution(REPLAY_USER, cfg.id, source="replay"):   # هوية المالك الوهمي في القاعدة المؤقتة
        rep = build_cycle(llm).run(ctx)
    wall = int((time.perf_counter() - t0) * 1000)
    cpu = int((time.process_time() - c0) * 1000)
    peak_kb = tracemalloc.get_traced_memory()[1] // 1024
    return {"route": (rep.get("route") or {}).get("route") or "legacy", "wall_ms": wall, "modeled_ms": M.modeled_ms(),
            "cpu_ms": cpu, "peak_kb": peak_kb,
            "memory_reads": M.counts.get("memory_read", 0), "agent_memory_reads": M.counts.get("agent_memory_read", 0),
            "memory_writes": M.counts.get("memory_write", 0) + M.counts.get("agent_memory_write", 0),
            "db_selects": M.counts.get("db_select", 0), "db_writes": M.counts.get("db_write", 0),
            "phase_count": len(rep.get("phase_timings_ms") or {}) + len(rep.get("phase_skips") or {}),
            "stage_count": len(rep.get("stages") or rep.get("phase_timings_ms") or {})
            + (0 if rep.get("stages") else len(rep.get("phase_skips") or {})),
            "phase_checkpoints": M.counts.get("checkpoint_phase", 0),
            "layout": rep.get("phase_layout") or "legacy18",
            "phase_timings_ms": rep.get("phase_timings_ms") or {},
            "llm_calls": M.counts.get("llm", 0), "tokens_in": M.tokens_in, "tokens_out": M.tokens_out,
            "x_reads": M.counts.get("x_read", 0), "x_writes_simulated": len(M.writes),
            "search": M.counts.get("search", 0), "content": M.counts.get("content", 0),
            "mcp_cache": [c["cache"] for c in rep.get("tool_call_log") or []],
            "phase_skips": sorted((rep.get("phase_skips") or {}).keys()),
            "phase_errors": rep.get("phase_errors") or [],
            "results": [(r.get("capability"), r.get("status"), str(r.get("error") or "")[:120])
                        for r in rep.get("results") or []]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--out", default=str(ROOT / "docs" / "acceptance" / "aeos_efficiency" / "replay.json"))
    a = ap.parse_args()
    if not os.environ.get("MOJ_TEST_DATABASE_URL"):
        from sqlalchemy.engine import make_url

        from app.db.database import SQLALCHEMY_DATABASE_URL
        os.environ["MOJ_TEST_DATABASE_URL"] = make_url(SQLALCHEMY_DATABASE_URL).set(
            database="postgres").render_as_string(hide_password=False)
    os.environ.pop("AEOS_CYCLE_PROFILE", None)
    os.environ["TOPIC_SEMANTIC"] = "0"           # لا تضمين حقيقي (شبكة/رصيد): المسار الحتمي بالكلمات
    from app.aeos.employee import topic_intel

    topic_intel.embedder_factory = lambda: None
    from app.db.testing import use_temp_database

    use_temp_database()
    from scripts.security_fixture import setup

    token = setup(REPLAY_USER, create_db=False)
    from app.aeos.security import gateway

    gateway.current.reset(token)
    llm = CountingLLM()
    import tracemalloc

    instrument()
    tracemalloc.start()
    out = {"note": "محاكاة معزولة: نموذج وموصلات وهمية، الكتابة على X محاكاة. الزمن النموذجي = نداءات × كلفة ثابتة.",
           "cost_ms": COST_MS, "repeat": a.repeat, "scenarios": {}}
    for name, sc in SCENARIOS.items():
        out["scenarios"][name] = {}
        for prof in ("legacy", "v2"):
            runs = {"cold": [], "warm": []}
            for _ in range(a.repeat):
                cfg, ws = make_employee(prof, sc["counters"]), TmpWorkspace()
                if name == "scheduled_quiet":      # لقطة رصد صالحة من دورة سابقة (حالة «لا جديد»)
                    run_once(cfg, ws, {**sc, "counters": {}}, llm)
                    cfg.runtime_state.counters = dict(sc["counters"])
                runs["cold"].append(run_once(cfg, ws, sc, llm))
                cfg.runtime_state.counters = dict(sc["counters"])
                runs["warm"].append(run_once(cfg, ws, sc, llm))
            summ = {}
            for temp, rs in runs.items():
                summ[temp] = {k: (round(statistics.fmean(r[k] for r in rs), 1),
                                  round(statistics.pstdev(r[k] for r in rs), 1))
                              for k in ("wall_ms", "modeled_ms", "cpu_ms", "peak_kb", "llm_calls", "tokens_in",
                                        "tokens_out", "x_reads", "x_writes_simulated", "search", "content",
                                        "memory_reads", "agent_memory_reads", "memory_writes", "db_selects",
                                        "db_writes", "phase_count", "stage_count", "phase_checkpoints")}
                summ[temp]["layout"] = rs[-1]["layout"]
                walls = sorted(r["wall_ms"] for r in rs)
                summ[temp]["wall_p50"] = walls[len(walls) // 2]
                summ[temp]["wall_p95"] = walls[min(len(walls) - 1, int(round(0.95 * (len(walls) - 1))))]
                names = {n for r in rs for n in r["phase_timings_ms"]}
                summ[temp]["phase_ms"] = {n: round(statistics.fmean(r["phase_timings_ms"].get(n, 0) for r in rs), 1)
                                          for n in sorted(names)}
                summ[temp]["route"] = rs[-1]["route"]
                summ[temp]["results"] = rs[-1]["results"]
                summ[temp]["phase_skips"] = rs[-1]["phase_skips"]
                summ[temp]["phase_errors"] = rs[-1]["phase_errors"]
                summ[temp]["mcp_cache"] = rs[-1]["mcp_cache"]
            out["scenarios"][name][prof] = summ
            print(name, prof, json.dumps({t: {k: summ[t][k] for k in ("route", "wall_p50", "llm_calls", "x_reads",
                                                                      "x_writes_simulated", "memory_reads",
                                                                      "agent_memory_reads", "db_selects",
                                                                      "stage_count", "phase_checkpoints")}
                                              for t in summ},
                                         ensure_ascii=False))
    p = Path(a.out)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print("written", p)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
