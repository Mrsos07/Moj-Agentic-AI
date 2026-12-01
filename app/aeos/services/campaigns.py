"""
متابعة حملة الفريق حتى نهايتها: نتيجة واحدة موحّدة تصل للمالك في المحادثة التي أمر منها.

قيس 2026-11-12: المنسّق يقول «ستصلك الروابط هنا في الشات فور النشر»، لكن ما وصل كان سرد دورة
طويل لكل موظف في محادثته هو (بلا رابط أصلاً)، فالمالك لا يعرف بنظرة واحدة: مَن نشر، وأين الرابط،
ومَن فشل ولماذا.

منذ 2026-11-29 الحملة سير عمل دائم في PostgreSQL (``workflows``): لا قاموس في الذاكرة ولا مؤقّت محلي،
فإعادة تشغيل الخادم لا تُسقط حملة ولا خلاصتها. هذه الوحدة واجهة توافق فوق ``workflows``.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from . import workflows as WF

TIMEOUT_SEC = 40 * 60


def start(user_id: Optional[int], session_id: Optional[str], topic: str, steps: List[Dict[str, Any]],
          timeout: float = TIMEOUT_SEC) -> str:
    """``steps``: ``{employee_id, handle, payload, caps, label}`` — تُنشأ الحملة وخطواتها في معاملة واحدة."""
    return WF.create_campaign(int(user_id), session_id, topic, steps, timeout_s=int(timeout))


def record(step_id: Optional[str], ok: bool, url: str = "", detail: str = "", kind: str = "",
           retryable: bool = False, task_id: Optional[str] = None, lease_token: Optional[int] = None) -> None:
    WF.record_step_result(step_id, ok, url, detail, kind, retryable=retryable, task_id=task_id,
                          lease_token=lease_token)


def active(user_id: Optional[int]) -> List[Dict[str, Any]]:
    return WF.active(user_id)
