"""graph ingest — tracked, retryable episodes for the Graphiti knowledge graph.

Revision ID: 0009_graph_ingest
Revises: 0008_memory_index

An episode is PENDING until the graph worker confirms Graphiti actually extracted and stored it
(COMPLETED), retries with backoff, and ends FAILED after the maximum attempts; acceptance is never success.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0009_graph_ingest"
down_revision: Union[str, Sequence[str], None] = "0008_memory_index"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "graph_ingest",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("employee_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("name", sa.String(length=200).with_variant(sa.Text(), "postgresql"), nullable=False),
        sa.Column("source_description", sa.String(length=500).with_variant(sa.Text(), "postgresql"), nullable=True),
        sa.Column("payload", sa.Text(), nullable=False),
        sa.Column("digest", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="PENDING", nullable=False),
        sa.Column("outcome", sa.String(length=16), nullable=True),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("available_at", sa.DateTime(), nullable=True),
        sa.Column("lease_until", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.String(length=1000).with_variant(sa.Text(), "postgresql"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("employee_id", "digest", name="uq_graph_ingest_employee_digest"),
    )
    op.create_index("ix_graph_ingest_claim", "graph_ingest", ["status", "available_at"], unique=False)
    op.create_index("ix_graph_ingest_employee", "graph_ingest", ["employee_id", "created_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_graph_ingest_employee", table_name="graph_ingest")
    op.drop_index("ix_graph_ingest_claim", table_name="graph_ingest")
    op.drop_table("graph_ingest")
