"""Store aggregate editions and dedicated business robot receipts, never email addresses."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261223_0079"
down_revision = "20261221_0079"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(sa.text("""
        INSERT INTO access_pages
            (page_key, page_name, module_name, route_patterns, sort_order, is_active, created_at, updated_at)
        VALUES ('D11', '线索日报', '管理后台', '["/admin/clue-daily"]', 18, true, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
        ON CONFLICT (page_key) DO NOTHING
    """))
    op.execute(sa.text("""
        INSERT INTO role_page_permissions (role, page_key, is_allowed, updated_by, updated_at)
        VALUES ('admin','D11',true,'system-seed',CURRENT_TIMESTAMP),
               ('store','D11',false,'system-seed',CURRENT_TIMESTAMP)
        ON CONFLICT (role, page_key) DO NOTHING
    """))
    op.create_table(
        "clue_daily_editions",
        sa.Column("report_date", sa.Date(), primary_key=True),
        sa.Column("revision", sa.Integer(), primary_key=True),
        sa.Column("publication_id", sa.String(64), nullable=False),
        sa.Column("source_revision", sa.String(64), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("content", sa.JSON().with_variant(JSONB(), "postgresql"), nullable=False),
    )
    op.create_table(
        "clue_daily_robots",
        sa.Column("target", sa.String(8), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("group_name", sa.String(80), nullable=False),
        sa.Column("encrypted_key", sa.Text(), nullable=False),
        sa.Column("key_digest", sa.String(64), unique=True, nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("send_at", sa.String(5)),
        sa.Column("updated_by", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "clue_daily_deliveries",
        sa.Column("report_date", sa.Date(), primary_key=True),
        sa.Column("target", sa.String(8), primary_key=True),
        sa.Column("revision", sa.Integer(), primary_key=True),
        sa.Column("part", sa.Integer(), primary_key=True),
        sa.Column("group_name", sa.String(80), nullable=False),
        sa.Column("key_digest", sa.String(64), nullable=False),
        sa.Column("content_digest", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("operator", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.execute("DELETE FROM role_page_permissions WHERE page_key = 'D11'")
    op.execute("DELETE FROM access_pages WHERE page_key = 'D11'")
    for table in ("clue_daily_deliveries", "clue_daily_robots", "clue_daily_editions"):
        op.drop_table(table)
