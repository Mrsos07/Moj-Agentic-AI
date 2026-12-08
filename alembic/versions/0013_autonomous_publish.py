"""Record each autonomous X publication reservation in the action journal."""
from alembic import op
import sqlalchemy as sa

revision = "0013_autonomous_publish"
down_revision = "0012_llm_usage"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("aeos_action_journal", sa.Column("autonomous_publish_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("aeos_action_journal", "autonomous_publish_at")
