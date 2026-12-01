"""services — shared business state across processes, and the registry of running service instances.

Revision ID: 0011_services
Revises: 0010_workflows

``shared_state`` replaces per-process dicts that held business state (pending X confirmations, the campaign plan
awaiting approval, clone jobs, media pools, internal-callback nonces…), so any API replica or worker sees the same
state. ``service_instances`` is the service registry: each process heartbeats its roles and readiness, and an
admin can ask one to drain (``desired_state``).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0011_services"
down_revision: Union[str, Sequence[str], None] = "0010_workflows"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "shared_state",
        sa.Column("id", sa.String(length=250), nullable=False),
        sa.Column("namespace", sa.String(length=48), nullable=False),
        sa.Column("key", sa.String(length=200), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("namespace", "key", name="uq_shared_state_namespace_key"),
    )
    op.create_index("ix_shared_state_expires", "shared_state", ["expires_at"], unique=False)
    op.create_index("ix_shared_state_user", "shared_state", ["namespace", "user_id"], unique=False)
    op.create_table(
        "service_instances",
        sa.Column("id", sa.String(length=120), nullable=False),
        sa.Column("roles", sa.String(length=200), nullable=False),
        sa.Column("host", sa.String(length=255), nullable=True),
        sa.Column("pid", sa.Integer(), nullable=True),
        sa.Column("version", sa.String(length=64), nullable=True),
        sa.Column("state", sa.String(length=16), server_default="STARTING", nullable=False),
        sa.Column("desired_state", sa.String(length=16), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(), nullable=True),
        sa.Column("details", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_service_instances_heartbeat", "service_instances", ["heartbeat_at"], unique=False)
    with op.batch_alter_table("task_checkpoints", schema=None) as batch_op:
        batch_op.add_column(sa.Column("owner_instance", sa.String(length=120), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("task_checkpoints", schema=None) as batch_op:
        batch_op.drop_column("owner_instance")
    op.drop_index("ix_service_instances_heartbeat", table_name="service_instances")
    op.drop_table("service_instances")
    op.drop_index("ix_shared_state_user", table_name="shared_state")
    op.drop_index("ix_shared_state_expires", table_name="shared_state")
    op.drop_table("shared_state")
