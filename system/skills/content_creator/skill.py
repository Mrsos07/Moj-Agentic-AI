"""مهارة موظف مركّبة: content_creator — قناتا daily_content_creator وviral_content_creator (كودهما في مجلديهما)."""
from __future__ import annotations

from app.aeos.skills.composite import CompositeSkill


class ContentCreatorSkill(CompositeSkill):
    name = "content_creator"
    channels = ("daily_content_creator", "viral_content_creator")
