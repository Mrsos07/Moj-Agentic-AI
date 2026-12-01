"""workflows — durable campaigns: workflows, steps, an append-only event log, and step-scoped external actions.

Revision ID: 0010_workflows
Revises: 0009_graph_ingest

Replaces the in-process ``_CAMPAIGNS`` dict and its ``threading.Timer``. ``aeos_action_journal.workflow_step_id`` links
every external action (post/like/reply) to the workflow step that caused it; inside a step the journal key is
step-scoped, so a retried or resumed step can never repeat an action that succeeded or might have happened.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0010_workflows"
down_revision: Union[str, Sequence[str], None] = "0009_graph_ingest"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TEXT = sa.Text()


def _free(n: int):
    return sa.String(length=n).with_variant(sa.Text(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "workflows",
        sa.Column("id", sa.String(length=40), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("session_id", sa.String(length=255), nullable=True),
        sa.Column("title", _free(500), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="RUNNING", nullable=False),
        sa.Column("correlation_id", sa.String(length=64), nullable=False),
        sa.Column("deadline_at", sa.DateTime(), nullable=False),
        sa.Column("summary_text", _TEXT, nullable=True),
        sa.Column("summary_sent_at", sa.DateTime(), nullable=True),
        sa.Column("meta_json", _TEXT, nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_workflows_user_id"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_workflows_user_status", "workflows", ["user_id", "status", "created_at"], unique=False)
    op.create_index("ix_workflows_open_deadline", "workflows", ["status", "deadline_at"], unique=False)
    op.create_table(
        "workflow_steps",
        sa.Column("id", sa.String(length=40), nullable=False),
        sa.Column("workflow_id", sa.String(length=40), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("employee_id", sa.String(length=64), nullable=False),
        sa.Column("handle", sa.String(length=64), nullable=False),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("label", _free(300), nullable=True),
        sa.Column("payload_json", _TEXT, nullable=False),
        sa.Column("expected_caps_json", _TEXT, nullable=False),
        sa.Column("status", sa.String(length=16), server_default="PENDING", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("max_attempts", sa.Integer(), server_default="3", nullable=False),
        sa.Column("available_at", sa.DateTime(), nullable=True),
        sa.Column("lease_owner", sa.String(length=120), nullable=True),
        sa.Column("lease_token", sa.Integer(), server_default="0", nullable=False),
        sa.Column("heartbeat_at", sa.DateTime(), nullable=True),
        sa.Column("task_id", sa.String(length=80), nullable=True),
        sa.Column("result_url", _free(1000), nullable=True),
        sa.Column("result_kind", sa.String(length=32), nullable=True),
        sa.Column("error", _TEXT, nullable=True),
        sa.Column("compensation", sa.String(length=16), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["workflow_id"], ["workflows.id"], name="fk_workflow_steps_workflow_id",
                                ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workflow_id", "seq", name="uq_workflow_steps_seq"),
    )
    op.create_index("ix_workflow_steps_claim", "workflow_steps", ["status", "available_at"], unique=False)
    op.create_index("ix_workflow_steps_workflow", "workflow_steps", ["workflow_id"], unique=False)
    op.create_table(
        "workflow_events",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("workflow_id", sa.String(length=40), nullable=False),
        sa.Column("step_id", sa.String(length=40), nullable=True),
        sa.Column("type", sa.String(length=40), nullable=False),
        sa.Column("data_json", _TEXT, nullable=True),
        sa.Column("correlation_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["workflow_id"], ["workflows.id"], name="fk_workflow_events_workflow_id",
                                ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_workflow_events_workflow", "workflow_events", ["workflow_id", "id"], unique=False)
    with op.batch_alter_table("aeos_action_journal", schema=None) as batch_op:
        batch_op.add_column(sa.Column("workflow_step_id", sa.String(length=40), nullable=True))
        batch_op.create_index("ix_aeos_action_journal_workflow_step_id", ["workflow_step_id"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("aeos_action_journal", schema=None) as batch_op:
        batch_op.drop_index("ix_aeos_action_journal_workflow_step_id")
        batch_op.drop_column("workflow_step_id")
    op.drop_index("ix_workflow_events_workflow", table_name="workflow_events")
    op.drop_table("workflow_events")
    op.drop_index("ix_workflow_steps_workflow", table_name="workflow_steps")
    op.drop_index("ix_workflow_steps_claim", table_name="workflow_steps")
    op.drop_table("workflow_steps")
    op.drop_index("ix_workflows_open_deadline", table_name="workflows")
    op.drop_index("ix_workflows_user_status", table_name="workflows")
    op.drop_table("workflows")
