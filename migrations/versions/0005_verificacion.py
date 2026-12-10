"""Motor de verificación (Fase 3a).

Revision ID: 0005_verificacion
Revises: 0004_api_tf
"""

from pathlib import Path

from alembic import op

revision = "0005_verificacion"
down_revision = "0004_api_tf"
branch_labels = None
depends_on = None

SQL_DIR = Path(__file__).resolve().parent.parent / "sql"


def upgrade() -> None:
    op.get_bind().connection.driver_connection.execute((SQL_DIR / "0005_verificacion.sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS tabi.verifications_due")
    op.execute("DROP INDEX IF EXISTS tabi.verifications_one_pending")
    op.execute("ALTER TABLE tabi.verifications DROP COLUMN IF EXISTS created_at, DROP COLUMN IF EXISTS last_attempt_on, "
               "DROP COLUMN IF EXISTS attempts, DROP COLUMN IF EXISTS rule_id")
