"""Soporte de la API firmada para ThinksFlow.

Revision ID: 0004_api_tf
Revises: 0003_agente_cobranzas
Create Date: 2026-12-08
"""

from pathlib import Path

from alembic import op

revision = "0004_api_tf"
down_revision = "0003_agente_cobranzas"
branch_labels = None
depends_on = None

SQL_DIR = Path(__file__).resolve().parent.parent / "sql"


def upgrade() -> None:
    op.get_bind().connection.driver_connection.execute((SQL_DIR / "0004_api_tf.sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("REVOKE DELETE ON tabi.idempotency_records FROM tabi_api")
    op.execute("REVOKE UPDATE (status) ON tabi.findings FROM tabi_api")
    op.execute("DROP INDEX IF EXISTS tabi.idempotency_created")
    op.execute("DROP INDEX IF EXISTS tabi.used_nonces_seen")
    op.execute("DROP INDEX IF EXISTS tabi.actions_feed")
    op.execute("ALTER TABLE tabi.actions DROP COLUMN IF EXISTS external_project_id")
