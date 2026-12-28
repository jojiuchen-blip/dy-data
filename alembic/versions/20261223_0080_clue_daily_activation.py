"""Invalidate the clue publication when store activation or account scope changes."""
from alembic import op
import sqlalchemy as sa

revision = "20261223_0080"
down_revision = "20261223_0079"
branch_labels = None
depends_on = None

TABLES = ("users", "user_store_scopes")


def upgrade():
    for table in TABLES:
        op.execute(sa.text(
            "INSERT INTO dashboard_publication_source_counters(source_name, generation, changed_at) "
            "VALUES (:name, 0, CURRENT_TIMESTAMP) ON CONFLICT (source_name) DO NOTHING"
        ).bindparams(name=table))
        if op.get_bind().dialect.name == "postgresql":
            op.execute("CREATE TRIGGER dashboard_publication_change AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE "
                       f"ON {table} FOR EACH STATEMENT EXECUTE FUNCTION dashboard_publication_track_change()")
        elif op.get_bind().dialect.name == "sqlite":
            for event in ("INSERT", "UPDATE", "DELETE"):
                op.execute(f"CREATE TRIGGER publication_{table}_{event.lower()} AFTER {event} ON {table} BEGIN "
                           "UPDATE dashboard_publication_source_counters SET generation=generation+1, "
                           f"changed_at=CURRENT_TIMESTAMP WHERE source_name='{table}'; END")


def downgrade():
    for table in TABLES:
        if op.get_bind().dialect.name == "postgresql":
            op.execute(f"DROP TRIGGER dashboard_publication_change ON {table}")
        elif op.get_bind().dialect.name == "sqlite":
            for event in ("insert", "update", "delete"):
                op.execute(f"DROP TRIGGER publication_{table}_{event}")
        op.execute(sa.text("DELETE FROM dashboard_publication_source_counters WHERE source_name=:name")
                   .bindparams(name=table))
