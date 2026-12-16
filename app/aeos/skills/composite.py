"""
مهارة مركّبة: مهارة وظيفية واحدة بقنوات داخلية (الدفعة الرابعة: 14 مهارة ← 8).

القناة هي كود المهارة القديمة نفسه (``system/skills/<اسم قديم>/skill.py``، ``kind: channel``) — لا إعادة
كتابة للسلوك. ما يتغيّر هو التنظيم:

- كل قناة تحتفظ باسمها القديم وأولوية حجزها (``claim_priority``) ومالك حجزها: سجلات التعلّم (``arm =
  فعل|مصدر``) والإيقاف المؤقت والعدادات لا تختلط، وترتيب الحوض بين القنوات ومهارات أخرى (الاقتباس 60
  بين التفاعل 90 والتايم لاين 10) لا يتغيّر.
- القناة مفعّلة إذا ثُبّتت المهارة الأم ولم يعطّل المالك القناة (``skills_opt_out``)، أو إذا ثُبّت اسمها
  القديم وحده: من فعّل مهارة وأوقف أخرى تُفعَّل قناته الأصلية فقط — الترحيل لا يوسّع الصلاحيات.
- ``always_on`` على الأم = كل قنواتها (الأوامر المباشرة).
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Iterable, List

from .base import ISkill, ProposedAction

if TYPE_CHECKING:  # pragma: no cover
    from ..cognition.context import ExecutionContext

logger = logging.getLogger("aeos.skills.composite")


class CompositeSkill(ISkill):
    #: أسماء القنوات (المجلدات القديمة) بالترتيب
    channels: tuple = ()

    def __init__(self) -> None:
        self._instances: List[ISkill] | None = None

    def channel_instances(self) -> List[ISkill]:
        if self._instances is None:
            from .system_skills import channel_class

            out = []
            for slug in self.channels:
                cls = channel_class(slug)
                if cls is None:
                    raise RuntimeError(f"skill {self.name}: channel {slug} not found in system/skills")
                out.append(cls())
            self._instances = out
        return self._instances

    @property
    def claim_priority(self) -> int:  # type: ignore[override]
        return max((getattr(c, "claim_priority", 0) for c in self.channel_instances()), default=0)

    @property
    def uses_capabilities(self) -> List[str]:  # type: ignore[override]
        return list(dict.fromkeys(c for ch in self.channel_instances() for c in getattr(ch, "uses_capabilities", [])))

    def enabled_channels(self, installed: Iterable[str], opt_out: Iterable[str] = ()) -> List[ISkill]:
        installed, opt_out = set(installed or ()), set(opt_out or ())
        whole = getattr(self, "always_on", False) or self.name in installed
        return [ch for ch in self.channel_instances()
                if ch.name in installed or (whole and (getattr(self, "always_on", False) or ch.name not in opt_out))]

    def propose(self, context: "ExecutionContext") -> List[ProposedAction]:
        """احتياطي إن استُدعيت المهارة الأم مباشرة: قنواتها المفعّلة بترتيب أولوية الحجز."""
        rules = context.config.business_rules or {}
        out: List[ProposedAction] = []
        for ch in sorted(self.enabled_channels(context.config.installed_skills, rules.get("skills_opt_out")),
                         key=lambda c: getattr(c, "claim_priority", 0), reverse=True):
            for p in ch.propose(context) or []:
                p.source = p.source or ch.name
                out.append(p)
        return out
