"""Esquema base: tenants, SM360, agentes, hallazgos, acciones, auditoría, RLS y privilegios.

Revision ID: 0001_base
Revises:
Create Date: 2026-12-08
"""

from pathlib import Path

from alembic import op

revision = "0001_base"
down_revision = None
branch_labels = None
depends_on = None

SQL_DIR = Path(__file__).resolve().parent.parent / "sql"


def upgrade() -> None:
    # El archivo tiene varias sentencias, bloques $$ ... $$ y '%' de format():
    # se envía tal cual por la conexión psycopg, sin parámetros (protocolo simple),
    # dentro de la transacción de Alembic.
    sql = (SQL_DIR / "0001_base.sql").read_text(encoding="utf-8")
    op.get_bind().connection.driver_connection.execute(sql)


def downgrade() -> None:
    op.execute("DROP SCHEMA IF EXISTS sm360 CASCADE")
    op.execute("DROP SCHEMA IF EXISTS tabi CASCADE")
