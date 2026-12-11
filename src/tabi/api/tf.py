"""/v1/tf/*: integración con gestores de acciones (ThinksFlow), por pull firmado (ADR-004).

Flujo: TF trae acciones (GET) -> humano aprueba o rechaza en la Bandeja (decision) ->
TF crea la tarea y confirma (ack: APPROVED -> PENDING) -> TF informa avances (events).
TABI nunca llama a TF y nunca ejecuta efectos externos por sí mismo.
"""

import base64
import binascii
import json
import unicodedata
import uuid
from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import Connection, text

from tabi.agents.overdue import status_with_due_date, tenant_today
from tabi.api.actions_view import SELECT_ACTIONS, load_action, to_contract
from tabi.api.deps import Caller, engine, idempotent, signed
from tabi.config import get_settings
from tabi.db import tenant_transaction

router = APIRouter(prefix="/v1/tf")
EMAIL = r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,}$"
OPEN_ACTION = ("PENDING", "IN_PROGRESS", "OVERDUE")

# Estados de tarea de ThinksFlow (TAREAS_ESTADOS: Pendiente, Asignada, En ejecución, En revisión, Completada,
# Bloqueada, Postergada, Cancelada). Confirmado en la Fase 2d con la instalación de prueba. Un estado no listado
# deja la acción EN EJECUCIÓN; el vencimiento lo decide TABI con due_date (tabi.agents.overdue).
TF_STATUS = {"pendiente": "PENDING", "completada": "EXECUTED", "completado": "EXECUTED",
             "cancelada": "CANCELLED", "cancelado": "CANCELLED", "anulada": "CANCELLED", "anulado": "CANCELLED",
             "vencida": "OVERDUE", "atrasada": "OVERDUE"}


def _norm(value: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", value.strip().lower()) if unicodedata.category(c) != "Mn")


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: str = Field(pattern="^(APPROVE|REJECT)$")
    decided_by: str = Field(pattern=EMAIL, max_length=254)
    reason: str | None = Field(default=None, max_length=500)
    owner_email: str | None = Field(default=None, pattern=EMAIL, max_length=254)
    due_date: date | None = None
    expected_version: int = Field(ge=1)


class Ack(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_id: str = Field(min_length=1, max_length=100)
    project_id: str = Field(min_length=1, max_length=100)


class TaskEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_type: str = Field(pattern="^(STATUS_CHANGED|PROGRESS_UPDATED|COMMENT_ADDED|EVIDENCE_ATTACHED|"
                                    "OWNER_CHANGED|DUE_DATE_CHANGED)$")
    occurred_at: datetime
    actor: str = Field(pattern=EMAIL, max_length=254)
    task_status: str | None = Field(default=None, max_length=50)
    progress_pct: float | None = Field(default=None, ge=0, le=100)
    comment: str | None = Field(default=None, max_length=2000)
    evidence_url: str | None = Field(default=None, pattern=r"^https://\S{1,2000}$")


def _parse(model, body: bytes):
    try:
        return model.model_validate_json(body or b"{}")
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=json.loads(exc.json(include_url=False))) from None


def _uuid(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise HTTPException(status_code=404, detail="acción no encontrada") from None


def _record(conn: Connection, caller: Caller, action_id: str, event_type: str, actor: str, data: dict,
            idem: str | None, audit_after: dict) -> None:
    conn.execute(text("""
        INSERT INTO tabi.action_events (tenant_id, action_id, event_type, actor, occurred_at, data, idempotency_key)
        VALUES (current_setting('app.tenant_id'), :a, :t, :actor, COALESCE(CAST(:at AS timestamptz), now()),
                CAST(:d AS jsonb), CAST(:k AS uuid))
    """), {"a": action_id, "t": event_type, "actor": actor, "at": data.get("occurred_at"),
           "d": json.dumps(data, default=str), "k": idem})
    conn.execute(text("""
        INSERT INTO tabi.domain_events (tenant_id, event_type, aggregate_id, payload)
        VALUES (current_setting('app.tenant_id'), :t, :a, CAST(:p AS jsonb))
    """), {"t": event_type, "a": action_id, "p": json.dumps(audit_after, default=str)})
    conn.execute(text("""
        INSERT INTO tabi.audit_log (tenant_id, actor, action, object_type, object_id, after)
        VALUES (current_setting('app.tenant_id'), :actor, :t, 'action', :a, CAST(:af AS jsonb))
    """), {"actor": f"{actor} via {caller.actor}", "t": event_type, "a": action_id,
           "af": json.dumps(audit_after, default=str)})


def _bump(conn: Connection, action_id: str, sets: str, params: dict) -> None:
    conn.execute(text(f"UPDATE tabi.actions SET {sets}, version = version + 1, updated_at = clock_timestamp() "
                      "WHERE action_id = :a"), {"a": action_id, **params})


def _finding_status(conn: Connection, finding_id, to: str, from_: tuple[str, ...]) -> None:
    conn.execute(text(f"UPDATE tabi.findings SET status = :s WHERE finding_id = :f AND status IN {from_}"),
                 {"s": to, "f": finding_id})


# ------------------------------------------------------------------ feed
def _decode_cursor(cursor: str | None) -> tuple[str, str]:
    if not cursor:
        return "-infinity", "00000000-0000-0000-0000-000000000000"
    try:
        ts, action_id = base64.urlsafe_b64decode(cursor.encode()).decode().split("|")
        datetime.fromisoformat(ts)
        return ts, str(uuid.UUID(action_id))
    except (ValueError, binascii.Error, UnicodeDecodeError):
        raise HTTPException(status_code=422, detail="cursor inválido") from None


@router.get("/actions")
def list_actions(cursor: str | None = Query(default=None, max_length=200),
                 limit: int = Query(default=50, ge=1, le=100),
                 caller: Caller = Depends(signed("tf.actions"))) -> dict:
    ts, last_id = _decode_cursor(cursor)
    settings = get_settings()
    with tenant_transaction(engine(), caller.tenant_id) as conn:
        rows = conn.execute(text(SELECT_ACTIONS + """
             WHERE a.updated_at <= now() - make_interval(secs => :lag)
               AND (a.updated_at, a.action_id) > (CAST(:ts AS timestamptz), CAST(:id AS uuid))
             ORDER BY a.updated_at, a.action_id
             LIMIT :lim
        """), {"lag": settings.feed_lag_seconds, "ts": ts, "id": last_id, "lim": limit + 1}).mappings().all()
    items = rows[:limit]
    if items:
        last = items[-1]
        next_cursor = base64.urlsafe_b64encode(f"{last['updated_at'].isoformat()}|{last['action_id']}".encode()).decode()
    else:
        next_cursor = cursor or ""
    return {"items": [to_contract(r, settings.public_base_url) for r in items],
            "next_cursor": next_cursor, "has_more": len(rows) > limit}


# -------------------------------------------------------------- decision
@router.post("/actions/{action_id}/decision")
async def decide(action_id: str, request: Request, caller: Caller = Depends(signed("tf.actions"))):
    body = await request.body()
    d = _parse(Decision, body)
    action_id = _uuid(action_id)
    if d.decision == "REJECT" and not (d.reason or "").strip():
        raise HTTPException(status_code=422, detail="el rechazo exige motivo")
    idem = request.headers.get("idempotency-key")

    def handler(conn: Connection) -> tuple[int, dict]:
        a = load_action(conn, action_id, for_update=True)
        if a is None:
            return 404, {"detail": "acción no encontrada"}
        if a["status"] != "PROPOSED":
            return 409, {"detail": f"la acción ya fue decidida (estado {a['status']})"}
        if a["version"] != d.expected_version:
            return 409, {"detail": "la acción cambió; vuelva a cargarla", "version": a["version"]}
        approve = d.decision == "APPROVE"
        _bump(conn, action_id, "status = :s, owner_email = COALESCE(:o, owner_email), due_date = COALESCE(:due, due_date)",
              {"s": "APPROVED" if approve else "REJECTED", "o": d.owner_email, "due": d.due_date})
        conn.execute(text("""
            INSERT INTO tabi.approvals (tenant_id, action_id, decision, decided_by, reason)
            VALUES (current_setting('app.tenant_id'), :a, :d, :by, :r)
        """), {"a": action_id, "d": d.decision, "by": d.decided_by, "r": d.reason})
        if approve:
            _finding_status(conn, a["finding_id"], "IN_PROGRESS", ("OPEN", "PERSISTENT", "PARTIALLY_RESOLVED"))
        _record(conn, caller, action_id, "action.approved" if approve else "action.rejected", d.decided_by,
                {"reason": d.reason, "owner_email": d.owner_email, "due_date": d.due_date}, idem,
                {"decision": d.decision, "decided_by": d.decided_by, "from_version": a["version"]})
        return 200, to_contract(load_action(conn, action_id), get_settings().public_base_url)

    return await _run(request, body, caller, handler)


# ------------------------------------------------------------------- ack
@router.post("/actions/{action_id}/ack")
async def ack(action_id: str, request: Request, caller: Caller = Depends(signed("tf.actions"))):
    body = await request.body()
    k = _parse(Ack, body)
    action_id = _uuid(action_id)
    idem = request.headers.get("idempotency-key")

    def handler(conn: Connection) -> tuple[int, dict]:
        a = load_action(conn, action_id, for_update=True)
        if a is None:
            return 404, {"detail": "acción no encontrada"}
        if a["external_task_id"] is not None:
            if a["external_task_id"] == k.task_id:
                return 200, to_contract(a, get_settings().public_base_url)
            return 409, {"detail": "la acción ya tiene otra tarea asociada"}
        if a["status"] != "APPROVED":
            return 409, {"detail": f"solo se confirman acciones aprobadas (estado {a['status']})"}
        _bump(conn, action_id, "status = 'PENDING', external_system = :sys, external_task_id = :t, "
                               "external_project_id = :p",
              {"sys": caller.client_system, "t": k.task_id, "p": k.project_id})
        _record(conn, caller, action_id, "action.acknowledged", caller.actor,
                {"task_id": k.task_id, "project_id": k.project_id}, idem,
                {"task_id": k.task_id, "project_id": k.project_id})
        return 200, to_contract(load_action(conn, action_id), get_settings().public_base_url)

    return await _run(request, body, caller, handler)


# ---------------------------------------------------------------- events
@router.post("/actions/{action_id}/events", status_code=202)
async def events(action_id: str, request: Request, caller: Caller = Depends(signed("tf.actions"))):
    body = await request.body()
    e = _parse(TaskEvent, body)
    action_id = _uuid(action_id)
    idem = request.headers.get("idempotency-key")

    def handler(conn: Connection) -> tuple[int, dict]:
        a = load_action(conn, action_id, for_update=True)
        if a is None:
            return 404, {"detail": "acción no encontrada"}
        if a["external_task_id"] is None:
            return 409, {"detail": "la acción aún no tiene tarea asociada (falta ack)"}
        new_status = a["status"]
        if e.event_type == "STATUS_CHANGED" and e.task_status and a["status"] in OPEN_ACTION:
            new_status = TF_STATUS.get(_norm(e.task_status), "IN_PROGRESS")
            # TF no tiene estado "Vencida": con la fecha compromiso pasada, un estado abierto sigue OVERDUE.
            new_status = status_with_due_date(new_status, a["due_date"], tenant_today(conn))
            if new_status != a["status"]:
                _bump(conn, action_id, "status = :s", {"s": new_status})
                if new_status == "EXECUTED":
                    _finding_status(conn, a["finding_id"], "PENDING_VERIFICATION", ("IN_PROGRESS", "OPEN"))
        _record(conn, caller, action_id, "tf." + e.event_type.lower(), e.actor,
                e.model_dump(mode="json"), idem, {"event_type": e.event_type, "task_status": e.task_status,
                                                  "action_status": new_status})
        return 202, {"accepted": True, "action_status": new_status}

    return await _run(request, body, caller, handler)


async def _run(request: Request, body: bytes, caller: Caller, handler):
    from starlette.concurrency import run_in_threadpool
    return await run_in_threadpool(idempotent, request, body, caller, handler)



# ---------------------------------------------------------------- informe
@router.get("/reports/latest")
def latest_report(include_html: bool = False, caller: Caller = Depends(signed("reports.read"))) -> dict:
    """Último informe semanal de la empresa de la llave (docs/07). Solo lectura."""
    with tenant_transaction(engine(), caller.tenant_id) as conn:
        r = conn.execute(text("""
            SELECT report_id, period_start, period_end, version, data_as_of, data_reliable, figures,
                   figures_sha256, generated_at, html
              FROM tabi.reports WHERE kind = 'WEEKLY'
             ORDER BY period_start DESC, version DESC LIMIT 1
        """)).mappings().first()
    if r is None:
        raise HTTPException(status_code=404, detail="aún no hay informes")
    out = {"report_id": str(r["report_id"]), "period_start": r["period_start"].isoformat(),
           "period_end": r["period_end"].isoformat(), "version": r["version"],
           "data_as_of": r["data_as_of"].isoformat() if r["data_as_of"] else None,
           "data_reliable": r["data_reliable"], "generated_at": r["generated_at"].isoformat(),
           "figures_sha256": r["figures_sha256"], "figures": r["figures"]}
    if include_html:
        out["html"] = r["html"]
    return out
