"""Separate finance register, independent of issued invoices and store statements."""
from alembic import op
import sqlalchemy as sa

revision = "20261224_0080"
down_revision = "20261221_0079"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "finance_registered_fees",
        sa.Column("statement_month", sa.String(7), primary_key=True),
        sa.Column("source_row", sa.Integer(), primary_key=True),
        sa.Column("sap_code", sa.String(128), nullable=False),
        sa.Column("subject", sa.String(255), nullable=False),
        sa.Column("promotion_cent", sa.BigInteger()),
        sa.Column("management_cent", sa.BigInteger()),
        sa.Column("source_sha256", sa.String(64), nullable=False),
        sa.Column("version", sa.String(64), nullable=False),
        sa.Column("expected_rows", sa.Integer(), nullable=False),
        sa.Column("registered_by", sa.String(128), nullable=False),
        sa.Column("registered_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("source_row >= 2 AND expected_rows > 0", name="ck_registered_rows"),
        sa.CheckConstraint("promotion_cent >= 0 AND management_cent >= 0", name="ck_registered_amount"),
    )


def downgrade() -> None:
    if op.get_context().as_sql or op.get_bind().execute(
        sa.text("SELECT 1 FROM finance_registered_fees LIMIT 1")
    ).first():
        raise RuntimeError("Verify that the finance register is empty before downgrade")
    op.drop_table("finance_registered_fees")
