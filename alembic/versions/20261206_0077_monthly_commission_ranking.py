"""Persist the immutable monthly commission ranking projection."""

from alembic import op
import sqlalchemy as sa


revision = "20261206_0077"
down_revision = "20261126_0076"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "dashboard_publication_commission_monthly",
        sa.Column("publication_id", sa.String(64), sa.ForeignKey("dashboard_publication_runs.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("month", sa.String(7), primary_key=True),
        sa.Column("store_id", sa.String(128), primary_key=True),
        sa.Column("product_type", sa.String(128), primary_key=True),
        sa.Column("is_formal", sa.Boolean(), primary_key=True),
        sa.Column("store_name", sa.String(255), nullable=False),
        sa.Column("sales_commission_base_cent", sa.BigInteger(), nullable=False),
        sa.Column("verified_commission_base_cent", sa.BigInteger(), nullable=False),
        sa.Column("promotion_month_fee_cent", sa.BigInteger(), nullable=False),
    )


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM dashboard_publication_commission_monthly LIMIT 1")).first():
        raise RuntimeError("Retain published monthly ranking evidence; use a forward migration.")
    op.drop_table("dashboard_publication_commission_monthly")
