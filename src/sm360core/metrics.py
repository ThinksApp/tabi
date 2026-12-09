"""Métricas de cobranza para la Metrics API (contracts/sm360-metrics-api.v1.yaml).

Todas las funciones reciben una conexión abierta con tenant_transaction: RLS
garantiza que solo vean datos de ese tenant. Todo cálculo es SQL determinístico.

Supuesto documentado: la fecha de pago de un documento se deduce de las fotos
diarias (el día siguiente a la última foto en que figuró abierto). Por eso hace
falta tener fotos de todos los días; un día sin foto adelantaría la fecha de pago.
"""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import Connection, text

from sm360core.rules import BUCKETS

FRESHNESS_MAX_AGE = timedelta(hours=36)


def _num(value) -> float:
    return float(value) if isinstance(value, Decimal) else float(value or 0)


def freshness(conn: Connection, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    row = conn.execute(text("""
        SELECT
          (SELECT tenant_id FROM tabi.tenants LIMIT 1) AS tenant_id,
          (SELECT max(finished_at) FROM sm360.sync_runs WHERE dataset = 'ar_documents' AND status = 'ok') AS last_ok,
          (SELECT source_system FROM sm360.sync_runs WHERE dataset = 'ar_documents' AND status = 'ok'
            ORDER BY finished_at DESC LIMIT 1) AS source_system,
          (SELECT max(started_at) FROM sm360.sync_runs WHERE dataset = 'ar_documents' AND status = 'failed') AS last_failed,
          (SELECT error FROM sm360.sync_runs WHERE dataset = 'ar_documents' AND status = 'failed'
            ORDER BY started_at DESC LIMIT 1) AS last_error,
          (SELECT max(snapshot_date) FROM sm360.ar_snapshots) AS last_snapshot
    """)).mappings().one()
    if row["last_failed"] and (row["last_ok"] is None or row["last_failed"] > row["last_ok"]):
        status = "FAILED"
    elif row["last_ok"] and now - row["last_ok"] <= FRESHNESS_MAX_AGE:
        status = "OK"
    else:
        status = "STALE"
    return {
        "tenant_id": row["tenant_id"],
        "last_sync_at": row["last_ok"].isoformat() if row["last_ok"] else None,
        "last_snapshot_date": row["last_snapshot"].isoformat() if row["last_snapshot"] else None,
        "source_system": row["source_system"],
        "status": status,
        "last_error": row["last_error"] if status == "FAILED" else None,
    }


def _data_as_of(conn: Connection, as_of: date) -> str:
    """Momento de la última sincronización correcta hasta el día consultado (trazabilidad)."""
    value = conn.execute(text("""
        SELECT max(finished_at) FROM sm360.sync_runs
         WHERE dataset = 'ar_documents' AND status = 'ok' AND finished_at::date <= :d
    """), {"d": as_of}).scalar()
    if value is None:
        return datetime.combine(as_of, datetime.min.time(), tzinfo=timezone.utc).isoformat()
    return value.isoformat()


def _currency(conn: Connection) -> str:
    return conn.execute(text("SELECT currency FROM tabi.tenants LIMIT 1")).scalar() or "CLP"


def open_items(conn: Connection, as_of: date, overdue_only: bool = False,
               customer_code: str | None = None, limit: int = 500, offset: int = 0) -> dict:
    filters = "s.snapshot_date = :d"
    params: dict = {"d": as_of, "limit": limit, "offset": offset}
    if overdue_only:
        filters += " AND s.days_overdue > 0"
    if customer_code:
        filters += " AND s.customer_code = :c"
        params["c"] = customer_code

    totals = conn.execute(text(f"""
        SELECT COALESCE(sum(open_amount), 0) AS open_amount,
               COALESCE(sum(open_amount) FILTER (WHERE days_overdue > 0), 0) AS overdue_amount
          FROM sm360.ar_snapshots s WHERE {filters}
    """), params).mappings().one()
    by_bucket = {b: 0.0 for b in BUCKETS}
    for r in conn.execute(text(f"""
        SELECT bucket, sum(open_amount) AS amount FROM sm360.ar_snapshots s
         WHERE {filters} GROUP BY bucket
    """), params).mappings():
        by_bucket[r["bucket"]] = _num(r["amount"])

    rows = conn.execute(text(f"""
        SELECT s.doc_entry, d.doc_num, s.doc_type, s.customer_code, c.customer_name, d.doc_date,
               s.due_date, d.total_amount, s.open_amount, s.days_overdue, s.bucket, c.sales_person
          FROM sm360.ar_snapshots s
          LEFT JOIN sm360.ar_documents d
                 ON d.tenant_id = s.tenant_id AND d.doc_type = s.doc_type AND d.doc_entry = s.doc_entry
          LEFT JOIN sm360.customers c
                 ON c.tenant_id = s.tenant_id AND c.customer_code = s.customer_code
         WHERE {filters}
         ORDER BY s.days_overdue DESC, s.open_amount DESC, s.doc_entry
         LIMIT :limit OFFSET :offset
    """), params).mappings().all()

    open_amount = _num(totals["open_amount"])
    overdue_amount = _num(totals["overdue_amount"])
    total_rows = conn.execute(text(f"SELECT count(*) FROM sm360.ar_snapshots s WHERE {filters}"), params).scalar_one()
    return {
        "data_as_of": _data_as_of(conn, as_of),
        "currency": _currency(conn),
        "totals": {
            "open_amount": open_amount,
            "overdue_amount": overdue_amount,
            "overdue_pct": round(100 * overdue_amount / open_amount, 2) if open_amount else 0.0,
            "by_bucket": by_bucket,
        },
        "items": [{
            "doc_entry": r["doc_entry"], "doc_num": r["doc_num"], "doc_type": r["doc_type"],
            "customer_code": r["customer_code"], "customer_name": r["customer_name"],
            "doc_date": r["doc_date"].isoformat() if r["doc_date"] else None,
            "due_date": r["due_date"].isoformat(), "total_amount": _num(r["total_amount"]),
            "open_amount": _num(r["open_amount"]), "days_overdue": r["days_overdue"],
            "bucket": r["bucket"], "sales_person": r["sales_person"],
        } for r in rows],
        "next_cursor": str(offset + limit) if offset + limit < total_rows else None,
    }


def payment_behavior(conn: Connection, as_of: date, window_days: int = 90,
                     customer_code: str | None = None) -> dict:
    params = {"d": as_of, "w": window_days, "c": customer_code}
    customer_filter = "AND customer_code = :c" if customer_code else ""
    paid = conn.execute(text(f"""
        WITH docs AS (
          SELECT doc_type, doc_entry, customer_code, due_date, max(snapshot_date) AS last_open
            FROM sm360.ar_snapshots
           WHERE snapshot_date <= :d AND snapshot_date >= CAST(:d AS date) - 2 * :w - 1 {customer_filter}
           GROUP BY doc_type, doc_entry, customer_code, due_date
        ), closed AS (
          SELECT customer_code, due_date, last_open + 1 AS paid_date FROM docs WHERE last_open < :d
        )
        SELECT customer_code,
               count(*) FILTER (WHERE paid_date > CAST(:d AS date) - :w) AS cur_n,
               avg(paid_date - due_date) FILTER (WHERE paid_date > CAST(:d AS date) - :w) AS cur_avg,
               count(*) FILTER (WHERE paid_date <= CAST(:d AS date) - :w
                                  AND paid_date > CAST(:d AS date) - 2 * :w) AS prev_n,
               avg(paid_date - due_date) FILTER (WHERE paid_date <= CAST(:d AS date) - :w
                                                   AND paid_date > CAST(:d AS date) - 2 * :w) AS prev_avg
          FROM closed GROUP BY customer_code
    """), params).mappings().all()
    overdue = conn.execute(text(f"""
        SELECT customer_code,
               COALESCE(sum(open_amount) FILTER (WHERE snapshot_date = :d AND days_overdue > 0), 0) AS now_amt,
               COALESCE(sum(open_amount) FILTER (WHERE snapshot_date = CAST(:d AS date) - 30
                                                   AND days_overdue > 0), 0) AS ago_amt
          FROM sm360.ar_snapshots
         WHERE snapshot_date IN (:d, CAST(:d AS date) - 30) {customer_filter}
         GROUP BY customer_code
    """), params).mappings().all()

    out: dict[str, dict] = {}
    for r in paid:
        out[r["customer_code"]] = {
            "customer_code": r["customer_code"],
            "docs_paid_current_window": r["cur_n"],
            "avg_days_late_current_window": round(_num(r["cur_avg"]), 1) if r["cur_avg"] is not None else None,
            "docs_paid_previous_window": r["prev_n"],
            "avg_days_late_previous_window": round(_num(r["prev_avg"]), 1) if r["prev_avg"] is not None else None,
            "overdue_amount_30d_ago": 0.0, "overdue_amount_now": 0.0,
        }
    for r in overdue:
        item = out.setdefault(r["customer_code"], {
            "customer_code": r["customer_code"], "docs_paid_current_window": 0,
            "avg_days_late_current_window": None, "docs_paid_previous_window": 0,
            "avg_days_late_previous_window": None,
        })
        item["overdue_amount_30d_ago"] = _num(r["ago_amt"])
        item["overdue_amount_now"] = _num(r["now_amt"])
    return {"data_as_of": _data_as_of(conn, as_of),
            "items": [out[k] for k in sorted(out)]}


def documents_status(conn: Connection, doc_entries: list[int], as_of: date) -> dict:
    rows = conn.execute(text("""
        WITH req AS (SELECT unnest(CAST(:ids AS int[])) AS doc_entry)
        SELECT r.doc_entry,
               (d.doc_entry IS NOT NULL OR EXISTS (
                   SELECT 1 FROM sm360.ar_snapshots h WHERE h.doc_entry = r.doc_entry AND h.snapshot_date <= :d
               )) AS found,
               COALESCE((SELECT sum(s.open_amount) FROM sm360.ar_snapshots s
                          WHERE s.doc_entry = r.doc_entry AND s.snapshot_date = :d), 0) AS open_amount,
               d.canceled, d.total_amount, d.paid_to_date
          FROM req r
          LEFT JOIN sm360.ar_documents d ON d.doc_entry = r.doc_entry AND d.doc_type <> 'CREDIT_NOTE'
         ORDER BY r.doc_entry
    """), {"ids": doc_entries, "d": as_of}).mappings().all()
    items = []
    for r in rows:
        open_amount = _num(r["open_amount"])
        reason = None
        if r["found"] and open_amount == 0:
            if r["canceled"]:
                reason = "CANCELLED"
            elif r["total_amount"] is not None and r["paid_to_date"] is not None \
                    and r["paid_to_date"] >= r["total_amount"]:
                reason = "PAID"
            else:
                reason = "UNKNOWN"  # p. ej. nota de crédito: requiere extraer ORCT/ORIN (brecha B7)
        items.append({"doc_entry": r["doc_entry"], "found": bool(r["found"]),
                      "open_amount": open_amount, "closed_reason": reason})
    return {"data_as_of": _data_as_of(conn, as_of), "items": items}
