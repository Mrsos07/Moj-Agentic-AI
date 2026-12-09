"""Authorize selected X actions from a journaled cycle within the employee's limits."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from .policy import AUTONOMOUS_X_TOOLS


@dataclass
class CycleAction:
    principal: object
    context: object
    capability: str
    journal_entry: int
    attempted: bool = False

    def reserve(self, username, account):
        self.attempted = True
        self.context.journal.reserve_x_action(
            self.journal_entry, self.context.config, self.capability, username, account)
        return True


_current = ContextVar("aeos_reserved_x_action", default=None)


@contextmanager
def cycle_action(context, action):
    """Install authority only at the trusted execution phase after the durable gate ran."""
    from .gateway import current

    authorization = None
    entry = context.scratch.get("_journal_entry")
    if entry is not None and action.capability in AUTONOMOUS_X_TOOLS.values():
        authorization = CycleAction(current.get(), context, action.capability, entry)
    token = _current.set(authorization)
    try:
        yield
    finally:
        _current.reset(token)


def reservation(principal, row, tool, account):
    active = _current.get()
    if (active is None or row is None or row.platform != "x" or row.status != "active"
            or active.principal != principal or principal.agent != row.id
            or active.capability != AUTONOMOUS_X_TOOLS.get(tool)):
        return None
    return lambda: active.reserve(row.account_username, account)


def was_attempted():
    active = _current.get()
    return active is not None and active.attempted
