"""Definición del Agente de Cobranzas v1.0.0.

Revision ID: 0003_agente_cobranzas
Revises: 0002_sm360_core
Create Date: 2026-12-08
"""

from pathlib import Path

from alembic import op

revision = "0003_agente_cobranzas"
down_revision = "0002_sm360_core"
branch_labels = None
depends_on = None

SQL_DIR = Path(__file__).resolve().parent.parent / "sql"


def upgrade() -> None:
    op.get_bind().connection.driver_connection.execute(
        (SQL_DIR / "0003_agente_cobranzas.sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("DELETE FROM tabi.agent_definitions WHERE agent_code = 'COLLECTIONS' AND agent_version = '1.0.0'")
