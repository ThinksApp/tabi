"""Foto diaria de la cartera abierta (cierra la brecha B2 del diagnóstico).

La foto de un día se calcula desde `sm360.ar_documents` (estado actual) y es
idempotente: tomarla dos veces el mismo día reemplaza la anterior.
"""

from datetime import date

from sqlalchemy import Connection, text

from sm360core.rules import BUCKET_SQL

_DAYS = "(CAST(:d AS date) - d.due_date)"

TAKE_SNAPSHOT_SQL = f"""
INSERT INTO sm360.ar_snapshots (tenant_id, snapshot_date, doc_type, doc_entry, customer_code,
                                due_date, open_amount, days_overdue, bucket)
SELECT d.tenant_id, CAST(:d AS date), d.doc_type, d.doc_entry, d.customer_code, d.due_date,
       d.open_amount, {_DAYS}, {BUCKET_SQL.format(d=_DAYS)}
  FROM sm360.ar_documents d
 WHERE d.open_amount > 0
   AND NOT d.canceled
   AND d.doc_type <> 'CREDIT_NOTE'
   AND d.doc_date <= CAST(:d AS date)
"""


def take_snapshot(conn: Connection, snapshot_date: date) -> int:
    """Debe ejecutarse dentro de tenant_transaction (RLS limita al tenant)."""
    conn.execute(text("DELETE FROM sm360.ar_snapshots WHERE snapshot_date = :d"), {"d": snapshot_date})
    return conn.execute(text(TAKE_SNAPSHOT_SQL), {"d": snapshot_date}).rowcount
