"""مهارة موظف مركّبة: source_research — قناة trend_watcher (كودها في مجلدها، الاسم القديم بديل)."""
from __future__ import annotations

from app.aeos.skills.composite import CompositeSkill


class SourceResearchSkill(CompositeSkill):
    name = "source_research"
    channels = ("trend_watcher",)
