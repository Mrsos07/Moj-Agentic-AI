# خادم MCP مدمج في النظام — المصدر الوحيد لهذا الخادم (system/mcps).
# يحمّله app/aeos/mcp/catalog.py عند الإقلاع.
"""
TopicVideoMCP — أداة «فيديو الموضوع» للطلب المباشر (معاينة):

``find_topic_video(text, topic)``: نفس مسار النشر التلقائي (``employee.topic_video.find``) بجلسة حساب **الموظف**
ونموذجه — فيديو X حقيقي منسوب، أو تضمين منسوب، أو مخزون Pixabay المرخّص — لكن بلا نشر وبلا تسجيل الملف
«مستخدماً» (``preview=True``)، فيبقى متاحاً حين ينشر الموظف فعلاً.
"""
from __future__ import annotations

import logging
from typing import List

from app.aeos.mcp.base import IMCPServer, MCPRequest, MCPResponse

logger = logging.getLogger("aeos.mcp.topic_video")


class TopicVideoMCP(IMCPServer):
    name = "topic_video"

    @property
    def tools(self) -> List[str]:
        return ["find_topic_video"]

    def health(self) -> bool:
        try:
            from app.aeos.employee import topic_video  # noqa: F401
            return True
        except Exception:  # noqa: BLE001
            return False

    @staticmethod
    def _employee(request: MCPRequest):
        from app.aeos.bootstrap import get_platform
        from app.aeos.security import gateway

        repo = get_platform().repository
        p = gateway.current.get()
        if request.employee_id:
            cfg = repo.get(request.employee_id)
        else:
            label = str(request.context.get("cookie_label") or "").strip().lstrip("@")
            cfg = repo.get_by_account("x", label) if label else None
        if cfg is None or not p or cfg.user_id != p.user_id:
            raise LookupError("لا يوجد وكيل من وكلائك على هذا الحساب — البحث يقرأ X بجلسة وكيل الحساب")
        return cfg

    def call(self, request: MCPRequest) -> MCPResponse:
        if request.tool != "find_topic_video":
            return MCPResponse.fail(f"unknown topic_video tool '{request.tool}'")
        text = str((request.params or {}).get("text") or "").strip()
        topic = str((request.params or {}).get("topic") or "").strip()
        if not text:
            return MCPResponse.fail("text is required")
        try:
            cfg = self._employee(request)
        except LookupError as exc:
            return MCPResponse.fail(str(exc))
        from app.aeos.employee import topic_video as TV
        from app.aeos.services import employee_data as ED

        ctx = ED._intel_context(cfg)
        ctx.emit_progress = lambda *a, **k: None
        try:
            hit = TV.find(ctx, text, topic, {"topic": topic} if topic else {}, preview=True)
        except Exception as exc:  # noqa: BLE001
            logger.exception("find_topic_video failed")
            return MCPResponse.fail(f"تعذّر البحث عن فيديو: {exc}")
        log = ctx.scratch.get("topic_video") or {}
        return MCPResponse.ok(text=format_result(cfg, hit, log),
                              structured={"found": bool(hit), "account": cfg.account_username,
                                          "picked": log.get("picked"), "trail": log.get("trail") or []})


def format_result(cfg, hit, log) -> str:
    who = f"@{cfg.account_username}"
    trail = [str(t) for t in (log.get("trail") or [])][:8]
    if not hit:
        lines = [f"🎬 لم أجد فيديو مطابقاً بحساب {who} — النشر سيكمل بالصورة المعتادة."]
    elif hit.get("source") == "x":
        how = "يُرفع الفيديو مع نسبة المصدر" if hit.get("mode") == "upload" else "يُضمَّن الفيديو منسوباً (رابط)"
        lines = [f"🎬 **فيديو X للحدث** من {hit.get('handle') or 'مصدر'} — {how}",
                 f"• التغريدة: {hit.get('tweet_url')}",
                 f"• ما يُضاف للنص: {(hit.get('text_suffix') or '').strip() or '—'}"]
        if hit.get("seconds"):
            lines.append(f"• المدة: {hit['seconds']:.0f} ث")
    else:
        lines = [f"🎬 **فيديو مخزون مرخّص (Pixabay)**: {hit.get('page_url') or hit.get('media_url')}"]
    if trail:
        lines.append("مسار القرار: " + " · ".join(trail))
    lines.append("معاينة فقط — لم يُنشر شيء ولم يُستهلك الفيديو.")
    return "\n".join(lines)
