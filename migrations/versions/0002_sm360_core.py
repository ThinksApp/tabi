"""SM360 Core: llaves de ingesta, tokens de servicio e índices de métricas.

Revision ID: 0002_sm360_core
Revises: 0001_base
Create Date: 2026-12-08
"""

from pathlib import Path

from alembic import op

revision = "0002_sm360_core"
down_revision = "0001_base"
branch_labels = None
depends_on = None

SQL_DIR = Path(__file__).resolve().parent.parent / "sql"


def upgrade() -> None:
    sql = (SQL_DIR / "0002_sm360_core.sql").read_text(encoding="utf-8")
    op.get_bind().connection.driver_connection.execute(sql)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS sm360.ar_documents_customer")
    op.execute("DROP INDEX IF EXISTS sm360.ar_snapshots_customer")
    op.execute("DROP INDEX IF EXISTS sm360.ar_snapshots_doc")
    op.execute("REVOKE DELETE ON sm360.ar_snapshots FROM sm360_ingest")
    op.execute("DROP TABLE IF EXISTS sm360.service_tokens")
    op.execute("DROP TABLE IF EXISTS sm360.ingest_keys")
