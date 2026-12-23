"""
مراحل AEOS التشغيلية الموحّدة (12 مرحلة) — ما يسجّله المحرك وينفّذه فعلاً منذ 2026-12-21.

كانت الدورة تسجّل 18 مرحلة وتعرضها في 12 «مجموعة» للتقارير فقط. الآن المحرك يسجّل 12 مرحلة؛ لكل مرحلة
خطوات داخلية بترتيب اعتمادها. الخطوات تحمل أسماء المراحل القديمة لأن عقود التخطي والتوقيت والتقارير ونقاط
الاستعادة القديمة مبنية عليها (FAST_SKIP / OPTIONAL_UNDER_PRESSURE / phase_skips / phase_timings_ms)؛ أما
الحدود الفعلية (فحص الميزانية بين المراحل، نقطة الاستعادة، حدث اكتمال المرحلة، توقيت المرحلة) فهي للمرحلة
الموحّدة. انظر ``cycle.CognitiveCycle`` لتنفيذ الخطوات، و``docs/AEOS_PHASES.md`` لخريطة الاعتمادات.

الترتيب مستخرج من الاعتمادات (لا من جدول الدمج المقترح وحده):
- التحليل (``analyze``) يقرأ الحدث وحده ⇒ يندمج مع الرصد قبل استخبارات الموضوع.
- الأولويات قبل الاستراتيجية، وكلتاهما قبل التفكير: التفكير (v2) يقرأ ``prioritized_goals`` و``content_plan``
  و``planning_prompt`` يقرأ ``strategy_block`` — في الترتيب القديم كان التفكير يسبقهما فلا يراهما.
- الدعم يقرأ الرصد والنتائج وعدّاد الخمول فقط، ولا يقرأ مخرجاته أحد داخل الدورة ⇒ مع التقييم والتعلّم.
- النقد بعد التعلّم (يقرأ ``experience``)، والذاكرة المعرفية بعد النقد (تحفظ ``critique``) ثم الحفظ.
"""
from __future__ import annotations

import os
from typing import Any, List, Sequence

#: ``unified`` (الافتراضي: 12 مرحلة) أو ``legacy18`` (التراجع: القائمة المسطّحة القديمة حرفياً)
LAYOUTS = ("unified", "legacy18")


def layout() -> str:
    value = (os.getenv("AEOS_PHASE_LAYOUT") or "unified").strip().lower()
    return value if value in LAYOUTS else "unified"


class Stage:
    """مرحلة تشغيلية موحّدة: خطوات داخلية بترتيب اعتمادها. ``begin`` يحسب العمل المشترك مرة للمرحلة."""

    def __init__(self, name: str, label: str, steps: Sequence[Any]) -> None:
        self.name = name
        self.label = label
        self.steps = tuple(steps)

    @property
    def step_names(self) -> List[str]:
        return [getattr(s, "name", "") for s in self.steps]

    def begin(self, context) -> None:   # noqa: ARG002 - نقطة توسعة للمراحل التي تتشارك قراءة
        return None

    def __repr__(self) -> str:   # pragma: no cover
        return f"Stage({self.name}: {'+'.join(self.step_names)})"


class OutcomeStage(Stage):
    """التقييم والتعلّم والدعم: كانت الثلاث تعيد فرز نتائج التنفيذ كلٌّ لنفسه — الآن ملخص واحد للدورة."""

    def begin(self, context) -> None:
        from .phases import cycle_outcome

        cycle_outcome(context, refresh=True)


#: الاعتمادات الموثّقة: الخطوة ← الخطوات التي يجب أن تسبقها، مع الحقل الذي يفرض ذلك (مقروء ← مكتوب).
#: اختبار ``verify_aeos_stages`` يتحقق أن الترتيب الفعلي يحترمها كلها — هي مصدر الترتيب لا نسخة منه.
STEP_DEPENDS = {
    "topic_intel": {"observe": "timeline/trend_tweets/top_posts/news (تُعلَّم _sem/_imp عليها)"},
    "emotion": {"observe": "observations.timeline_preview + mentions/top_posts (حسابات الدورة للرسم)"},
    "strategy": {"performance": "سجل الأداء المحدَّث بقراءة read_own_metrics (choose_plan)"},
    "think": {"prioritize": "prioritized_goals (planning_prompt + تفكير v2)",
              "strategy": "content_plan + strategy_block (planning_prompt + تفكير v2)"},
    "plan": {"observe": "مواد الرصد", "topic_intel": "_sem/_imp", "emotion": "graph_handle_facts/emotion_state",
             "analyze": "analysis", "think": "thought", "strategy": "content_plan",
             "prioritize": "prioritized_goals"},
    "decide": {"plan": "proposals", "emotion": "graph_handle_facts"},
    "guard": {"decide": "decisions"},
    "execute": {"guard": "decisions بعد المراجعة + guard_report"},
    "evaluate": {"execute": "execution_results"},
    "learn": {"execute": "execution_results", "guard": "guard_report.rejected_arms"},
    "support": {"observe": "observations.*_error", "execute": "execution_results"},
    "critique": {"learn": "experience/suspended_arms", "guard": "guard_report", "execute": "execution_results"},
    "graph_memory": {"critique": "critique", "learn": "lesson", "evaluate": "evaluation", "emotion": "emotion_state"},
    "save": {"decide": "decision_log", "plan": "plan_preview", "think": "thought", "learn": "lesson",
             "support": "runtime_state.flags (noop_streak/help_history)",
             "graph_memory": "آخر ما يعدّل الحالة قبل حفظها"},
}

#: المرحلة الموحّدة ← تسمية عربية (نقاط الاستعادة والواجهة)
STAGE_LABELS = {
    "observe_analyze": "الرصد والتحليل", "topic_intel": "استخبارات الموضوع", "performance": "تحليل الأداء",
    "behavioral_context": "السياق السلوكي", "priorities_strategy": "الأولويات والاستراتيجية",
    "think_plan": "التفكير والتخطيط", "decide": "اتخاذ القرار", "guard": "فحص المقترحات",
    "execute": "التنفيذ", "evaluate_learn_support": "التقييم والتعلم والدعم", "critique": "النقد والتحسين",
    "memory_save": "الذاكرة والحفظ",
}


def build_unified(planner: Any, decision_engine: Any, graph_memory: Any = None) -> List[Stage]:
    from .phases import (AnalyzePhase, CritiquePhase, DecidePhase, EmotionPhase, EvaluatePhase, ExecutePhase,
                         GraphMemoryPhase, LearnPhase, ObservePhase, PerformancePhase, PersonaGuardPhase, PlanPhase,
                         PrioritizePhase, SavePhase, StrategyPhase, SupportPhase, ThinkPhase, TopicIntelPhase)

    def S(name, *steps, cls=Stage):
        return cls(name, STAGE_LABELS[name], steps)

    return [
        S("observe_analyze", ObservePhase(), AnalyzePhase()),
        S("topic_intel", TopicIntelPhase()),
        S("performance", PerformancePhase()),
        S("behavioral_context", EmotionPhase(graph_memory)),
        S("priorities_strategy", PrioritizePhase(), StrategyPhase()),
        S("think_plan", ThinkPhase(), PlanPhase(planner)),
        S("decide", DecidePhase(decision_engine)),
        S("guard", PersonaGuardPhase()),
        S("execute", ExecutePhase()),
        S("evaluate_learn_support", EvaluatePhase(), LearnPhase(), SupportPhase(), cls=OutcomeStage),
        S("critique", CritiquePhase()),
        S("memory_save", GraphMemoryPhase(graph_memory), SavePhase()),
    ]
