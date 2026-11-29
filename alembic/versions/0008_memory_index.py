"""memory index — transactional outbox to the vector index, index build state, and full-text indexes.

Revision ID: 0008_memory_index
Revises: 0007_memory_lifecycle

PostgreSQL stays the source of truth: Qdrant is rebuilt from it at any time (scripts/memory_backfill.py).
The GIN full-text indexes are PostgreSQL only; historical SQLite import snapshots don't need them.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0008_memory_index"
down_revision: Union[str, Sequence[str], None] = "0007_memory_lifecycle"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_FTS = {"ix_agent_memories_fts": "agent_memories", "ix_employee_memories_fts": "employee_memories"}


def upgrade() -> None:
    op.create_table(
        "memory_outbox",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("item_key", sa.String(length=200), nullable=False),
        sa.Column("record_table", sa.String(length=16), nullable=True),
        sa.Column("record_id", sa.Integer(), nullable=True),
        sa.Column("scope", sa.String(length=100), nullable=True),
        sa.Column("op", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="PENDING", nullable=False),
        sa.Column("seq", sa.Integer(), server_default="1", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("available_at", sa.DateTime(), nullable=True),
        sa.Column("lease_until", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.String(length=1000).with_variant(sa.Text(), "postgresql"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("item_key", name="uq_memory_outbox_item_key"),
    )
    op.create_index("ix_memory_outbox_claim", "memory_outbox", ["status", "available_at"], unique=False)
    op.create_table(
        "memory_index_state",
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("dim", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="BUILDING", nullable=False),
        sa.Column("cursor_agent", sa.Integer(), server_default="0", nullable=False),
        sa.Column("cursor_layer", sa.Integer(), server_default="0", nullable=False),
        sa.Column("enqueued", sa.Integer(), server_default="0", nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("verified_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("name"),
    )
    if op.get_bind().dialect.name == "postgresql":
        for name, table in _FTS.items():
            op.execute(f"CREATE INDEX {name} ON {table} USING gin (to_tsvector('simple', content))")


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        for name in _FTS:
            op.execute(f"DROP INDEX IF EXISTS {name}")
    op.drop_table("memory_index_state")
    op.drop_index("ix_memory_outbox_claim", table_name="memory_outbox")
    op.drop_table("memory_outbox")
