"""Classify authorized operations. A source label never grants authority."""
from dataclasses import dataclass
from enum import Enum


VERSION = "aeos-execution-v4"
AUTONOMOUS_X_TOOLS = {"post_tweet": "publish_content", "post_thread": "publish_thread",
                      "like": "like_post", "quote": "quote_post", "reply": "reply_to_user"}
NAWAH_BRIEF_TOOLS = {"research", "brief"}
_AUTONOMOUS_X_ACTIONS = {f"mcp.x.{tool}" for tool in AUTONOMOUS_X_TOOLS}
_NAWAH_BRIEF_ACTIONS = {f"external.nawah_brief.{tool}" for tool in NAWAH_BRIEF_TOOLS}


class Decision(str, Enum):
    ALLOW = "ALLOW"
    REQUIRE_APPROVAL = "REQUIRE_APPROVAL"
    DENY = "DENY"


@dataclass(frozen=True)
class Verdict:
    decision: Decision
    reason: str


_CONFIGURATION = {
    "employee.permissions.update", "employee.tool.attach", "employee.tool.install",
    "employee.tool.delete", "employee.skill.create", "employee.skill.generate",
    "employee.skill.activate", "employee.skill.delete", "employee.delete",
    "chat.add_employee_skill", "chat.set_employee_skill",
    "chat.remember",  # This tool writes owner-trusted memory.
    "workspace.secret.store", "workspace.secret.read", "workspace.knowledge.write",
    "memory.delete", "conversation.delete", "workflow.retry_unknown",
}
_EXTERNAL = {
    "chat.order_publish", "chat.order_engage", "chat.order_mission", "chat.clone_identity",
    "account.batch", "account.login", "account.replace_session", "account.post",
    "account.schedule_post", "account.update_profile", "account.delete_account", "account.remove",
    "account.x_delete_account", "account.x_delete_tweet", "account.x_update_profile",
    "account.x_unfollow", "account.x_set_account_category", "identity.apply", "x.bulk_publish",
    "telegram.connect", "telegram.toggle", "telegram.disconnect",
}
_ACCOUNT_ALLOWED = {
    "account.create_session", "account.login_status", "account.x_post", "account.x_like",
    "account.x_repost", "account.x_follow", "account.x_reply", "account.x_bookmark",
    "account.x_fetch_timeline", "account.x_view_timeline",
}
_INTERNAL_FAMILIES = ("chat.", "memory.", "conversation.", "graph.", "workspace.",
                      "media.", "capability.", "mcp.")
_INTERNAL = {"runtime.submit", "runtime.run", "runtime.delegate", "sandbox.model", "identity.preview.read",
             "employee.control", "employee.tool.detach", "employee.skill.disable", "telegram.receive", "telegram.reply"}


def evaluate(action: str, *, reviewed_batch: bool = False, reserved_action: bool = False,
             trusted_brief: bool = False) -> Verdict:
    """Classify actions identified by validated server entry points."""
    if action.startswith("mcp.x.") and reviewed_batch:
        return Verdict(Decision.ALLOW, "approved_batch_call")
    if reserved_action and action in _AUTONOMOUS_X_ACTIONS:
        return Verdict(Decision.ALLOW, "autonomous_x_action_within_limits")
    if trusted_brief and action in _NAWAH_BRIEF_ACTIONS:
        return Verdict(Decision.ALLOW, "verified_nawah_brief_tool")
    if action == "campaign.dispatch":
        return Verdict(Decision.REQUIRE_APPROVAL, "interactive_campaign")
    if action in _CONFIGURATION or action.startswith("admin."):
        return Verdict(Decision.REQUIRE_APPROVAL, "sensitive_configuration_or_owner_data")
    if action in _EXTERNAL or action.startswith(("mcp.x.", "external.")):
        return Verdict(Decision.REQUIRE_APPROVAL, "protected_external_operation")
    if action in _ACCOUNT_ALLOWED:
        return Verdict(Decision.ALLOW, "authorized_account_operation")
    if action in _INTERNAL or action.startswith(_INTERNAL_FAMILIES):
        return Verdict(Decision.ALLOW, "authorized_internal_operation")
    return Verdict(Decision.DENY, "unclassified_action")
