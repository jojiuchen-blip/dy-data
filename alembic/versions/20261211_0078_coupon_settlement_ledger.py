"""Keep Douyin's coupon settlement ledger on the exact verification record."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20261211_0078"
down_revision = "20261206_0077"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "raw_douyin_verify_records",
        sa.Column("settlement_ledger", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=True),
    )


def downgrade():
    if op.get_bind().execute(
        sa.text("SELECT 1 FROM raw_douyin_verify_records WHERE settlement_ledger IS NOT NULL LIMIT 1")
    ).first():
        raise RuntimeError("Preserve coupon ledger evidence and roll back the application without downgrading the schema")
    op.drop_column("raw_douyin_verify_records", "settlement_ledger")
