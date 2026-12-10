"""Acciones vencidas (Fase 2d).

ThinksFlow no tiene un estado de tarea "Vencida", así que TABI decide el vencimiento con su propia
fecha compromiso: una acción abierta (PENDING o IN_PROGRESS) cuyo `due_date` es anterior a HOY en la
zona horaria de la empresa pasa a OVERDUE. Es un cálculo determinista; no usa IA.

Mientras siga vencida, un evento de ThinksFlow con un estado no terminal la mantiene en OVERDUE
(ver `status_with_due_date`). Completada o Cancelada la cierran igual que antes.
"""

import json
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, text

OVERDUE_FROM = ("PENDING", "IN_PROGRESS")
ACTOR = "system:overdue"


def tenant_today(conn: Connection, now: datetime | None = None) -> date:
    """Fecha de hoy en la zona horaria de la empresa de la transacción (app.tenant_id)."""
    tz = conn.execute(text("SELECT timezone FROM tabi.tenants WHERE tenant_id = current_setting('app.tenant_id')")).scalar()
    return (now or datetime.now(timezone.utc)).astimezone(ZoneInfo(tz or "America/Santiago")).date()


def status_with_due_date(new_status: str, due: date, today: date) -> str:
    """Un estado abierto con fecha compromiso pasada se informa como OVERDUE."""
    return "OVERDUE" if new_status in OVERDUE_FROM and due < today else new_status


def mark_overdue(conn: Connection, now: datetime | None = None) -> list[str]:
    """Marca como OVERDUE las acciones abiertas vencidas de la empresa. Idempotente. Devuelve los action_id."""
    today = tenant_today(conn, now)
    rows = conn.execute(text("""
        WITH due AS (
            SELECT action_id, status AS previous, due_date
              FROM tabi.actions
             WHERE status IN ('PENDING', 'IN_PROGRESS') AND due_date < :today
             FOR UPDATE
        )
        UPDATE tabi.actions a
           SET status = 'OVERDUE', version = a.version + 1, updated_at = clock_timestamp()
          FROM due
         WHERE a.action_id = due.action_id
     RETURNING a.action_id, due.previous, due.due_date
    """), {"today": today}).mappings().all()
    for r in rows:
        data = {"previous_status": r["previous"], "due_date": str(r["due_date"]), "today": str(today)}
        params = {"a": r["action_id"], "d": json.dumps(data)}
        conn.execute(text("""
            INSERT INTO tabi.action_events (tenant_id, action_id, event_type, actor, occurred_at, data)
            VALUES (current_setting('app.tenant_id'), :a, 'action.overdue', 'system:overdue', now(), CAST(:d AS jsonb))
        """), params)
        conn.execute(text("""
            INSERT INTO tabi.domain_events (tenant_id, event_type, aggregate_id, payload)
            VALUES (current_setting('app.tenant_id'), 'action.overdue', :a, CAST(:d AS jsonb))
        """), params)
        conn.execute(text("""
            INSERT INTO tabi.audit_log (tenant_id, actor, action, object_type, object_id, after)
            VALUES (current_setting('app.tenant_id'), 'system:overdue', 'action.overdue', 'action', :a, CAST(:d AS jsonb))
        """), params)
    return [str(r["action_id"]) for r in rows]
