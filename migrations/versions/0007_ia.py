"""Pasarela de IA (Fase 3c).

Revision ID: 0007_ia
Revises: 0006_informes
"""

from pathlib import Path

from alembic import op

revision = "0007_ia"
down_revision = "0006_informes"
branch_labels = None
depends_on = None

SQL_DIR = Path(__file__).resolve().parent.parent / "sql"


def upgrade() -> None:
    op.get_bind().connection.driver_connection.execute((SQL_DIR / "0007_ia.sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS tabi.llm_calls_tenant_month")
