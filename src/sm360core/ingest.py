"""Escritura de datos del ERP (conector o generador sintético) con trazabilidad por sync_run."""

import uuid
from datetime import date, datetime, timezone

from sqlalchemy import Connection, text

UPSERT_CUSTOMER_SQL = text("""
INSERT INTO sm360.customers (tenant_id, customer_code, customer_name, tax_id, is_natural_person,
                             credit_limit, payment_terms_days, sales_person, updated_at)
VALUES (current_setting('app.tenant_id'), :customer_code, :customer_name, :tax_id, :is_natural_person,
        :credit_limit, :payment_terms_days, :sales_person, now())
ON CONFLICT (tenant_id, customer_code) DO UPDATE SET
  customer_name = EXCLUDED.customer_name, tax_id = EXCLUDED.tax_id,
  is_natural_person = EXCLUDED.is_natural_person, credit_limit = EXCLUDED.credit_limit,
  payment_terms_days = EXCLUDED.payment_terms_days, sales_person = EXCLUDED.sales_person,
  updated_at = EXCLUDED.updated_at
""")

UPSERT_DOCUMENT_SQL = text("""
INSERT INTO sm360.ar_documents (tenant_id, doc_entry, doc_type, doc_num, customer_code, doc_date, due_date,
                                total_amount, paid_to_date, canceled, source_create_date, source_update_date,
                                sync_run_id)
VALUES (current_setting('app.tenant_id'), :doc_entry, :doc_type, :doc_num, :customer_code, :doc_date, :due_date,
        :total_amount, :paid_to_date, :canceled, :source_create_date, :source_update_date, :sync_run_id)
ON CONFLICT (tenant_id, doc_type, doc_entry) DO UPDATE SET
  doc_num = EXCLUDED.doc_num, customer_code = EXCLUDED.customer_code, doc_date = EXCLUDED.doc_date,
  due_date = EXCLUDED.due_date, total_amount = EXCLUDED.total_amount, paid_to_date = EXCLUDED.paid_to_date,
  canceled = EXCLUDED.canceled, source_create_date = EXCLUDED.source_create_date,
  source_update_date = EXCLUDED.source_update_date, sync_run_id = EXCLUDED.sync_run_id
""")

CUSTOMER_DEFAULTS = {"tax_id": None, "is_natural_person": None, "credit_limit": None,
                     "payment_terms_days": None, "sales_person": None}
DOCUMENT_DEFAULTS = {"canceled": False, "source_create_date": None, "source_update_date": None}


def start_sync_run(conn: Connection, source_system: str, dataset: str) -> str:
    run_id = str(uuid.uuid4())
    conn.execute(text("""
        INSERT INTO sm360.sync_runs (sync_run_id, tenant_id, source_system, dataset, started_at, status)
        VALUES (:id, current_setting('app.tenant_id'), :s, :ds, now(), 'running')
    """), {"id": run_id, "s": source_system, "ds": dataset})
    return run_id


def finish_sync_run(conn: Connection, run_id: str, received: int, rejected: int = 0,
                    finished_at: datetime | None = None, watermark: str | None = None) -> None:
    conn.execute(text("""
        UPDATE sm360.sync_runs SET status = 'ok', finished_at = :f, rows_received = :n,
               rows_rejected = :r, watermark = :w
         WHERE sync_run_id = :id
    """), {"id": run_id, "n": received, "r": rejected, "w": watermark,
           "f": finished_at or datetime.now(timezone.utc)})


def upsert_customers(conn: Connection, customers: list[dict]) -> int:
    if not customers:
        return 0
    conn.execute(UPSERT_CUSTOMER_SQL, [{**CUSTOMER_DEFAULTS, **c} for c in customers])
    return len(customers)


def upsert_documents(conn: Connection, documents: list[dict], sync_run_id: str | None) -> int:
    if not documents:
        return 0
    conn.execute(UPSERT_DOCUMENT_SQL, [{**DOCUMENT_DEFAULTS, **d, "sync_run_id": sync_run_id} for d in documents])
    return len(documents)


def insert_snapshot_rows(conn: Connection, rows: list[dict]) -> int:
    """Carga fotos históricas ya calculadas (solo el generador sintético). Idempotente."""
    if not rows:
        return 0
    conn.execute(text("""
        INSERT INTO sm360.ar_snapshots (tenant_id, snapshot_date, doc_type, doc_entry, customer_code,
                                        due_date, open_amount, days_overdue, bucket)
        VALUES (current_setting('app.tenant_id'), :snapshot_date, :doc_type, :doc_entry, :customer_code,
                :due_date, :open_amount, :days_overdue, :bucket)
        ON CONFLICT DO NOTHING
    """), rows)
    return len(rows)


def snapshot_dates(conn: Connection) -> set[date]:
    return set(conn.execute(text("SELECT DISTINCT snapshot_date FROM sm360.ar_snapshots")).scalars())
