"""memory lifecycle — provenance, trust, status, versions and TTL for agent_memories and employee_memories.

Revision ID: 0007_memory_lifecycle
Revises: 0006_postgres_stores

Existing rows are classified from the ``source`` already recorded in ``extra_metadata``; the
content of every row is left untouched.
"""
import json
import os
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0007_memory_lifecycle"
down_revision: Union[str, Sequence[str], None] = "0006_postgres_stores"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_FREE = sa.String(length=255).with_variant(sa.Text(), "postgresql")
_LEGACY_SOURCES = {"owner_ui": ("owner_ui", "owner", 1.0), "owner_explicit": ("owner_tool", "owner", 1.0),
                   "chat": ("conversation", "extracted", 0.7), "critique": ("self_critique", "derived", 0.6)}


def _lifecycle_columns(batch_op, with_usage: bool) -> None:
    batch_op.add_column(sa.Column("status", sa.String(length=16), server_default="ACTIVE", nullable=False))
    batch_op.add_column(sa.Column("status_reason", _FREE, nullable=True))
    batch_op.add_column(sa.Column("source_type", sa.String(length=32), server_default="legacy", nullable=False))
    batch_op.add_column(sa.Column("trust_level", sa.String(length=16), server_default="derived", nullable=False))
    batch_op.add_column(sa.Column("confidence", sa.Float(), nullable=True))
    batch_op.add_column(sa.Column("expires_at", sa.DateTime(), nullable=True))
    batch_op.add_column(sa.Column("embedding_model", sa.String(length=120), nullable=True))
    if with_usage:
        batch_op.add_column(sa.Column("updated_at", sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column("last_used_at", sa.DateTime(), nullable=True))


def upgrade() -> None:
    with op.batch_alter_table("agent_memories", schema=None) as batch_op:
        _lifecycle_columns(batch_op, with_usage=False)
        batch_op.add_column(sa.Column("version", sa.Integer(), server_default="1", nullable=False))
        batch_op.add_column(sa.Column("supersedes_id", sa.Integer(), nullable=True))
        batch_op.create_index(batch_op.f("ix_agent_memories_supersedes_id"), ["supersedes_id"], unique=False)
        batch_op.create_index("ix_agent_memories_scope_status_kind", ["scope", "status", "kind"], unique=False)
        batch_op.create_index("ix_agent_memories_status_expires", ["status", "expires_at"], unique=False)
    with op.batch_alter_table("employee_memories", schema=None) as batch_op:
        _lifecycle_columns(batch_op, with_usage=True)
        batch_op.create_index("ix_employee_memories_emp_layer_status", ["employee_id", "layer", "status"], unique=False)
        batch_op.create_index("ix_employee_memories_status_expires", ["status", "expires_at"], unique=False)

    bind = op.get_bind()
    groups = {}
    for row_id, kind, meta in bind.execute(sa.text("SELECT id, kind, extra_metadata FROM agent_memories")):
        try:
            source = (json.loads(meta) if meta else {}).get("source")
        except (TypeError, ValueError, AttributeError):
            source = None
        if kind == "summary":
            target = ("summary", "derived", 0.8)
        elif kind == "event":
            target = ("system_event", "system", 1.0)
        else:
            target = _LEGACY_SOURCES.get(source, ("legacy", "derived", 0.6))
        groups.setdefault(target, []).append(row_id)
    update = sa.text("UPDATE agent_memories SET source_type = :s, trust_level = :t, confidence = :c "
                     "WHERE id IN :ids").bindparams(sa.bindparam("ids", expanding=True))
    for (source, trust, confidence), ids in groups.items():
        for i in range(0, len(ids), 500):
            bind.execute(update, {"s": source, "t": trust, "c": confidence, "ids": ids[i:i + 500]})
    bind.execute(sa.text("UPDATE employee_memories SET updated_at = created_at"))


def downgrade() -> None:
    bind = op.get_bind()
    inactive = sum(bind.execute(sa.text(f"SELECT COUNT(*) FROM {t} WHERE status <> 'ACTIVE'")).scalar() or 0
                   for t in ("agent_memories", "employee_memories"))
    if inactive:
        if os.environ.get("MOJ_ALLOW_DESTRUCTIVE_DOWNGRADE") != "1":
            raise RuntimeError(f"{inactive} memories are superseded, archived, quarantined or deleted; the old "
                               "schema would expose them as active. Back up, then set "
                               "MOJ_ALLOW_DESTRUCTIVE_DOWNGRADE=1 to drop them.")
        for table in ("agent_memories", "employee_memories"):
            bind.execute(sa.text(f"DELETE FROM {table} WHERE status <> 'ACTIVE'"))
    with op.batch_alter_table("employee_memories", schema=None) as batch_op:
        batch_op.drop_index("ix_employee_memories_status_expires")
        batch_op.drop_index("ix_employee_memories_emp_layer_status")
        for name in ("last_used_at", "updated_at", "embedding_model", "expires_at", "confidence",
                     "trust_level", "source_type", "status_reason", "status"):
            batch_op.drop_column(name)
    with op.batch_alter_table("agent_memories", schema=None) as batch_op:
        batch_op.drop_index("ix_agent_memories_status_expires")
        batch_op.drop_index("ix_agent_memories_scope_status_kind")
        batch_op.drop_index(batch_op.f("ix_agent_memories_supersedes_id"))
        for name in ("supersedes_id", "version", "embedding_model", "expires_at", "confidence",
                     "trust_level", "source_type", "status_reason", "status"):
            batch_op.drop_column(name)
