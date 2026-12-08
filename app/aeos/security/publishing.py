"""Standing authorization for original X posts from a journaled cycle."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import os

from .policy import ORIGINAL_X_TOOLS


@dataclass
class Publication:
    principal: object
    context: object
    capability: str
    journal_entry: int
    attempted: bool = False

    def reserve(self, username, account):
        self.attempted = True
        self.context.journal.reserve_publication(
            self.journal_entry, self.context.config, self.capability, username, account)
        return True


_current = ContextVar("aeos_original_publication", default=None)


@contextmanager
def cycle_action(context, action):
    """Install authority only at the trusted execution phase after the durable gate ran."""
    from .gateway import current

    authorization = None
    entry = context.scratch.get("_journal_entry")
    if (entry is not None and action.capability in ORIGINAL_X_TOOLS.values()
            and not (action.params or {}).get("owner_directed")
            and not {"workflow_step_id", "directed_topic", "directed_engagement", "directed_mission"}.intersection(
                context.event.payload or {})):
        authorization = Publication(current.get(), context, action.capability, entry)
    token = _current.set(authorization)
    try:
        yield
    finally:
        _current.reset(token)


def reservation(principal, row, tool, account):
    active = _current.get()
    if (active is None or row is None or row.platform != "x" or row.status != "active"
            or active.principal != principal or principal.agent != row.id
            or active.capability != ORIGINAL_X_TOOLS.get(tool)):
        return None
    allowed = {entry.strip().casefold() for entry in os.getenv("AEOS_AUTONOMOUS_X_PUBLISH", "").split(",")}
    if f"{row.user_id}:{row.account_username}".casefold() not in allowed:
        return None
    return lambda: active.reserve(row.account_username, account)


def was_attempted():
    active = _current.get()
    return active is not None and active.attempted
