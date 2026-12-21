# خادم MCP مدمج في النظام — المصدر الوحيد لهذا الخادم (system/mcps).
# يحمّله app/aeos/mcp/catalog.py عند الإقلاع.
"""
XIntelligenceMCP — أدوات X Intelligence للطلب المباشر (المنسّق بأمر المالك أو موظف):

- ``analyze_post``: تغريدة بسياقها (الأب والردود والاقتباس) ووسائطها.
- ``analyze_media``: صورة أو فيديو (لقطات + تفريغ كلام).
- ``analyze_hashtag``: هاشتاق من 3 بحوث في X.

القراءة بجلسة حساب **الموظف** (playwright_x عبر بوابة الأمان) والنموذج عبر بوابة النموذج وميزانيته — نفس مسار
``interaction_intel.analyze_now`` الذي يستعمله الشات والدورات. قراءة فقط: لا نشر ولا تفاعل.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List

from app.aeos.mcp.base import IMCPServer, MCPRequest, MCPResponse

logger = logging.getLogger("aeos.mcp.x_intelligence")

#: الأداة ← (نوع التحليل، اسم الوسيط)
TOOLS = {"analyze_post": ("post", "url"), "analyze_media": ("media", "url"),
         "analyze_hashtag": ("hashtag", "hashtag")}


class XIntelligenceMCP(IMCPServer):
    name = "x_intelligence"

    @property
    def tools(self) -> List[str]:
        return list(TOOLS)

    def health(self) -> bool:
        try:
            import app.x_intelligence  # noqa: F401
            return True
        except Exception:  # noqa: BLE001
            return False

    @staticmethod
    def _employee(request: MCPRequest):
        """موظف الحساب: الموظف المستدعي نفسه، أو (للمنسّق) موظف الحساب الذي تحقّق المنسّق من ملكيته."""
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
            raise LookupError("لا يوجد وكيل من وكلائك على هذا الحساب — التحليل يقرأ X بجلسة وكيل الحساب")
        return cfg

    def call(self, request: MCPRequest) -> MCPResponse:
        spec = TOOLS.get(request.tool)
        if spec is None:
            return MCPResponse.fail(f"unknown x_intelligence tool '{request.tool}'")
        kind, arg = spec
        target = str((request.params or {}).get(arg) or "").strip()
        if not target:
            return MCPResponse.fail(f"{arg} is required")
        # روابط عامة فقط: وحدة الوسائط تقبل أيضاً مسار ملف داخل data/ (بيانات كل المستخدمين) — ليس لأداة يطلبها
        # المنسّق. العناوين الداخلية يرفضها ناقل الوسائط العام (SSRF) عند التنزيل.
        if arg == "url" and not target.lower().startswith(("https://", "http://")):
            return MCPResponse.fail("url يجب أن يكون رابط http(s) عاماً")
        try:
            cfg = self._employee(request)
        except LookupError as exc:
            return MCPResponse.fail(str(exc))
        from app.aeos.employee import interaction_intel as II
        from app.aeos.services import employee_data as ED

        try:
            env = II.analyze_now(ED._intel_context(cfg), kind, target)
        except Exception as exc:  # noqa: BLE001
            logger.exception("x_intelligence %s failed", request.tool)
            return MCPResponse.fail(f"تعذّر التحليل: {exc}")
        if not env.get("ok"):
            err = (env.get("error") or {}).get("message") or "خطأ غير معروف"
            return MCPResponse.fail(f"تعذّر التحليل: {err}")
        structured: Dict[str, Any] = {"kind": kind, "target": target, "account": cfg.account_username,
                                      "confidence": env.get("confidence"), "limitations": env.get("limitations")}
        return MCPResponse.ok(text=ED.format_x_analysis(kind, target, env, cfg), structured=structured)
