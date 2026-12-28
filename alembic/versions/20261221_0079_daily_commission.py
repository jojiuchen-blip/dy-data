"""Store-scoped read-only estimates independent of the formal monthly accounts."""

from alembic import op
import sqlalchemy as sa

revision = "20261221_0079"
down_revision = "20261211_0078"
branch_labels = None
depends_on = None
SOURCE_TABLES = ("account_qualification_observation", "account_qualification_snapshot",
                 "sku_fee_rule", "settlement_scope_rule", "dim_non_commission_owner_accounts")


def upgrade():
    op.create_table(
        "dashboard_publication_daily_commission",
        sa.Column("publication_id", sa.String(64), sa.ForeignKey("dashboard_publication_runs.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("store_id", sa.Text(), primary_key=True),
        sa.Column("direction", sa.String(12), primary_key=True),
        sa.Column("coupon_id", sa.Text(), primary_key=True),
        sa.Column("day", sa.Date(), primary_key=True),
        sa.Column("base_cent", sa.BigInteger(), nullable=False),
        sa.Column("fee_cent", sa.BigInteger(), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=False),
    )
    op.create_index("ix_daily_commission_date", "dashboard_publication_daily_commission", ["publication_id", "day"])
    if op.get_bind().dialect.name == "postgresql":
        for table in SOURCE_TABLES:
            op.execute(f"INSERT INTO dashboard_publication_source_counters (source_name, generation, changed_at) "
                       f"VALUES ('{table}', 0, clock_timestamp()) ON CONFLICT (source_name) DO NOTHING")
            op.execute(f'CREATE TRIGGER dashboard_publication_change AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE '
                       f'ON "{table}" FOR EACH STATEMENT EXECUTE FUNCTION dashboard_publication_track_change()')


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM dashboard_publication_daily_commission LIMIT 1")).first():
        raise RuntimeError("Retain published estimates. Use a forward migration.")
    op.drop_table("dashboard_publication_daily_commission")
    if op.get_bind().dialect.name == "postgresql":
        for table in SOURCE_TABLES:
            op.execute(f'DROP TRIGGER dashboard_publication_change ON "{table}"')
            op.execute(f"DELETE FROM dashboard_publication_source_counters WHERE source_name = '{table}'")
