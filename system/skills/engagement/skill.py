"""مهارة موظف مركّبة: engagement — قناتا community_engager وtimeline_engager (كودهما في مجلديهما)."""
from __future__ import annotations

from app.aeos.skills.composite import CompositeSkill


class EngagementSkill(CompositeSkill):
    name = "engagement"
    channels = ("community_engager", "timeline_engager")
