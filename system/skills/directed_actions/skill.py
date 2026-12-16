"""مهارة موظف مركّبة: directed_actions — قناتا directed_engager وdirected_mission (كودهما في مجلديهما)."""
from __future__ import annotations

from app.aeos.skills.composite import CompositeSkill


class DirectedActionsSkill(CompositeSkill):
    name = "directed_actions"
    always_on = True
    channels = ("directed_engager", "directed_mission")
