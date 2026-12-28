"""Add frozen reporting flags without rewriting or deleting old publications."""
from alembic import op
import sqlalchemy as sa

revision = "20261226_0156"
down_revision = "20261223_0080"
branch_labels = None
depends_on = None

FLAGS = (
    ("dashboard_ranking_orders", "order_verified"),
    ("dashboard_publication_clue_rounds", "management_follow_24h"),
    ("dashboard_ranking_rounds", "management_follow_24h"),
)


def upgrade():
    for table, flag in FLAGS:
        op.add_column(table, sa.Column(flag, sa.Integer(), nullable=False, server_default="0"))


def downgrade():
    for table, flag in reversed(FLAGS):
        op.drop_column(table, flag)
