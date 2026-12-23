"""
قائمة مراحل الدورة — مصدر واحد يبنيها للمحرك (``bootstrap``) ولأدوات القياس (``scripts/cycle_replay.py``)
واختبارات المحرك، فلا تتباعد قائمتان تُصانان منفصلتين.

``AEOS_PHASE_LAYOUT``: ``unified`` (الافتراضي، 12 مرحلة تشغيلية — ``stages.py``) أو ``legacy18`` (التراجع:
القائمة المسطّحة القديمة بالمراحل الـ18 نفسها). الخطوات في الحالتين نفس الكائنات؛ لا منطق مكرّر.
"""
from __future__ import annotations

from typing import Any, List, Optional


def build_legacy18(planner: Any, decision_engine: Any, graph_memory: Any = None) -> List[Any]:
    from .phases import (AnalyzePhase, CritiquePhase, DecidePhase, EmotionPhase, EvaluatePhase, ExecutePhase,
                         GraphMemoryPhase, LearnPhase, ObservePhase, PerformancePhase, PersonaGuardPhase, PlanPhase,
                         PrioritizePhase, SavePhase, StrategyPhase, SupportPhase, ThinkPhase, TopicIntelPhase)

    return [
        ObservePhase(), TopicIntelPhase(), PerformancePhase(),
        EmotionPhase(graph_memory),
        AnalyzePhase(), ThinkPhase(), StrategyPhase(), PrioritizePhase(),
        PlanPhase(planner), DecidePhase(decision_engine),
        PersonaGuardPhase(), ExecutePhase(),
        EvaluatePhase(), LearnPhase(), CritiquePhase(),
        GraphMemoryPhase(graph_memory), SupportPhase(), SavePhase(),
    ]


def build_phases(planner: Any, decision_engine: Any, graph_memory: Any = None,
                 layout: Optional[str] = None) -> List[Any]:
    from . import stages

    if (layout or stages.layout()) == "legacy18":
        return build_legacy18(planner, decision_engine, graph_memory)
    return stages.build_unified(planner, decision_engine, graph_memory)
