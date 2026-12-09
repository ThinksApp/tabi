"""/v1/admin/*: operación (scope 'admin'). No se publica a internet en el MVP (Caddy solo expone /v1/tf/*)."""

import json
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Connection, text
from sqlalchemy.exc import IntegrityError

from tabi.api.deps import Caller, engine, signed
from tabi.api.tf import _parse, _run
from tabi.db import tenant_transaction

router = APIRouter(prefix="/v1/admin")
admin = signed("admin")


class Suspend(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=3, max_length=500)


def _id(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise HTTPException(status_code=404, detail="no encontrado") from None


def _audit(conn: Connection, caller: Caller, action: str, object_type: str, object_id: str, after: dict) -> None:
    conn.execute(text("""
        INSERT INTO tabi.audit_log (tenant_id, actor, action, object_type, object_id, after)
        VALUES (current_setting('app.tenant_id'), :a, :ac, :ot, :oi, CAST(:af AS jsonb))
    """), {"a": caller.actor, "ac": action, "ot": object_type, "oi": object_id, "af": json.dumps(after)})


def _set_status(instance_id: str, status: str, reason: str | None, caller: Caller):
    def handler(conn: Connection) -> tuple[int, dict]:
        row = conn.execute(text("""
            UPDATE tabi.agent_instances SET status = :s, suspended_reason = :r, updated_at = now(), updated_by = :by
             WHERE agent_instance_id = :i RETURNING agent_instance_id, status
        """), {"s": status, "r": reason, "by": caller.actor, "i": instance_id}).first()
        if row is None:
            return 404, {"detail": "agente no encontrado"}
        _audit(conn, caller, f"agent_instance.{'suspended' if status == 'suspended' else 'resumed'}",
               "agent_instance", instance_id, {"reason": reason})
        return 200, {"agent_instance_id": instance_id, "status": status}
    return handler


@router.post("/agents/{agent_instance_id}/suspend")
async def suspend(agent_instance_id: str, request: Request, caller: Caller = Depends(admin)):
    body = await request.body()
    s = _parse(Suspend, body)
    return await _run(request, body, caller, _set_status(_id(agent_instance_id), "suspended", s.reason, caller))


@router.post("/agents/{agent_instance_id}/resume")
async def resume(agent_instance_id: str, request: Request, caller: Caller = Depends(admin)):
    body = await request.body()
    return await _run(request, body, caller, _set_status(_id(agent_instance_id), "active", None, caller))


@router.post("/agents/{agent_instance_id}/runs", status_code=202)
async def enqueue(agent_instance_id: str, request: Request, caller: Caller = Depends(admin)):
    body = await request.body()
    instance_id = _id(agent_instance_id)

    def handler(conn: Connection) -> tuple[int, dict]:
        inst = conn.execute(text("SELECT agent_version FROM tabi.agent_instances WHERE agent_instance_id = :i"),
                            {"i": instance_id}).first()
        if inst is None:
            return 404, {"detail": "agente no encontrado"}
        try:
            with conn.begin_nested():
                run_id = conn.execute(text("""
                    INSERT INTO tabi.agent_runs (tenant_id, agent_instance_id, agent_version, trigger, status)
                    VALUES (current_setting('app.tenant_id'), :i, :v, 'manual', 'queued') RETURNING run_id
                """), {"i": instance_id, "v": inst.agent_version}).scalar_one()
        except IntegrityError:
            return 409, {"detail": "ya hay una ejecución activa o encolada"}
        _audit(conn, caller, "agent_run.queued", "agent_run", str(run_id), {"agent_instance_id": instance_id})
        return 202, {"run_id": str(run_id)}

    return await _run(request, body, caller, handler)


@router.get("/findings")
def findings(status: str | None = Query(default=None, max_length=30),
             severity: str | None = Query(default=None, max_length=10),
             agent_code: str | None = Query(default=None, max_length=50),
             cursor: str | None = Query(default=None, pattern=r"^\d{1,7}$"),
             caller: Caller = Depends(admin)) -> dict:
    offset, limit = int(cursor or 0), 100
    with tenant_transaction(engine(), caller.tenant_id) as conn:
        rows = conn.execute(text("""
            SELECT f.finding_id, f.rule_id, f.entity_type, f.entity_id, f.indicator, f.severity, f.status,
                   f.priority_score, f.impact_potential, f.impact_estimated, f.currency, f.recurrence_of,
                   f.first_detected_at, f.last_observed_at, i.agent_code
              FROM tabi.findings f JOIN tabi.agent_instances i USING (agent_instance_id)
             WHERE (CAST(:s AS text) IS NULL OR f.status = :s) AND (CAST(:sev AS text) IS NULL OR f.severity = :sev)
               AND (CAST(:ac AS text) IS NULL OR i.agent_code = :ac)
             ORDER BY f.priority_score DESC NULLS LAST, f.finding_id
             LIMIT :lim OFFSET :off
        """), {"s": status, "sev": severity, "ac": agent_code, "lim": limit + 1, "off": offset}).mappings().all()
    return {"items": [dict(r) for r in rows[:limit]],
            "next_cursor": str(offset + limit) if len(rows) > limit else None}


@router.get("/findings/{finding_id}/explain")
def explain(finding_id: str, caller: Caller = Depends(admin)) -> dict:
    finding_id = _id(finding_id)
    with tenant_transaction(engine(), caller.tenant_id) as conn:
        f = conn.execute(text("""
            SELECT f.*, i.agent_code, i.human_owner_email FROM tabi.findings f
              JOIN tabi.agent_instances i USING (agent_instance_id) WHERE f.finding_id = :f
        """), {"f": finding_id}).mappings().first()
        if f is None:
            raise HTTPException(status_code=404, detail="no encontrado")
        q = lambda sql: [dict(r) for r in conn.execute(text(sql), {"f": finding_id}).mappings()]  # noqa: E731
        observations = q("SELECT run_id, data_as_of, observed_value, expected_value, deviation, severity, created_at "
                         "FROM tabi.finding_observations WHERE finding_id = :f ORDER BY observation_id DESC LIMIT 10")
        last_run = observations[0]["run_id"] if observations else None
        evidence = [dict(r) for r in conn.execute(text(
            'SELECT evidence_id, source, reference, as_of, "values", payload_sha256 FROM tabi.evidence '
            "WHERE finding_id = :f AND run_id = :r ORDER BY evidence_id"), {"f": finding_id, "r": last_run}).mappings()]
        actions = q("SELECT action_id, action_template, status, owner_email, due_date, payload->>'title' AS title, "
                    "external_task_id, version FROM tabi.actions WHERE finding_id = :f ORDER BY created_at")
        verifications = q("SELECT * FROM tabi.verifications WHERE finding_id = :f ORDER BY scheduled_for")
        run = conn.execute(text("SELECT run_id, agent_version, trigger, status, started_at, finished_at, data_as_of "
                                "FROM tabi.agent_runs WHERE run_id = :r"), {"r": last_run}).mappings().first()
    return {"finding": dict(f), "why": {"rule_id": f["rule_id"], "indicator": f["indicator"],
                                        "observed": observations[0] if observations else None},
            "evidence": evidence, "actions": actions, "verifications": verifications,
            "responsible": f["human_owner_email"], "run": dict(run) if run else None}


@router.get("/runs/{run_id}")
def run_detail(run_id: str, caller: Caller = Depends(admin)) -> dict:
    with tenant_transaction(engine(), caller.tenant_id) as conn:
        r = conn.execute(text("SELECT * FROM tabi.agent_runs WHERE run_id = :r"), {"r": _id(run_id)}).mappings().first()
    if r is None:
        raise HTTPException(status_code=404, detail="no encontrado")
    return dict(r)

