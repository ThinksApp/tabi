"""Informe ejecutivo semanal (Fase 3b).

Revision ID: 0006_informes
Revises: 0005_verificacion
"""

from pathlib import Path

from alembic import op

revision = "0006_informes"
down_revision = "0005_verificacion"
branch_labels = None
depends_on = None

SQL_DIR = Path(__file__).resolve().parent.parent / "sql"


def upgrade() -> None:
    op.get_bind().connection.driver_connection.execute((SQL_DIR / "0006_informes.sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS tabi.reports")
