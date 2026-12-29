"""Keep both date-of-volume and post-receipt evidence in immutable publications."""
from alembic import op
import sqlalchemy as sa

revision = "20261229_0157"
down_revision = "20261226_0156"
branch_labels = None
depends_on = None

TABLE = "dashboard_publication_self_store_verifications"


ROUNDS = ("dashboard_publication_clue_rounds", "dashboard_ranking_rounds")


def upgrade():
    for table in ROUNDS:
        op.add_column(table, sa.Column("linked_verification_numerator", sa.Integer(), nullable=False, server_default="0"))
    op.add_column(TABLE, sa.Column("last_verified_at", sa.DateTime(timezone=True), nullable=True))


def downgrade():
    for table in ROUNDS:
        op.drop_column(table, "linked_verification_numerator")
    op.drop_column(TABLE, "last_verified_at")
