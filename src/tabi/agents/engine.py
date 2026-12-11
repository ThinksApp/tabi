"""Motor de ejecución de agentes (rol tabi_runtime, siempre con el tenant fijado por RLS).

Garantías:
- Una sola ejecución activa por instancia (índice agent_runs_one_active).
- Idempotencia: finding_key y action_key (docs/02 §3.3); repetir una ejecución actualiza, no duplica.
- El agente no puede ampliar sus permisos: lee su configuración, nunca la escribe (privilegios de BD).
- Interruptor global y suspensión por instancia: la ejecución queda 'skipped' con motivo.
- Todo queda en audit_log (encadenado) y en domain_events (outbox para la API de la Fase 2c-2).
"""

import hashlib
import json
import logging
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import IntegrityError

from tabi.agents import cobranzas
from tabi.agents.metrics_client import MetricsClient, MetricsUnavailable
from tabi.db import tenant_transaction

log = logging.getLogger("tabi.engine")
CLOSED = ("RESOLVED", "DISMISSED", "NOT_VERIFIABLE")


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def finding_key(tenant_id: str, rule_id: str, entity_type: str, entity_id: str) -> str:
    return sha256_hex("|".join([tenant_id, cobranzas.AGENT_CODE, rule_id, entity_type, entity_id]))


def action_key(finding_id: str, template: str, cycle: int = 1) -> str:
    return sha256_hex(f"{finding_id}|{template}|{cycle}")


def _audit(conn: Connection, actor: str, action: str, object_type: str, object_id: str,
           after: dict | None, run_id: str) -> None:
    conn.execute(text("""
        INSERT INTO tabi.audit_log (tenant_id, actor, action, object_type, object_id, after, correlation_id)
        VALUES (current_setting('app.tenant_id'), :a, :ac, :ot, :oi, CAST(:af AS jsonb), :c)
    """), {"a": actor, "ac": action, "ot": object_type, "oi": object_id,
           "af": canonical(after) if after is not None else None, "c": run_id})


def _event(conn: Connection, event_type: str, aggregate_id: str, payload: dict) -> None:
    conn.execute(text("""
        INSERT INTO tabi.domain_events (tenant_id, event_type, aggregate_id, payload)
        VALUES (current_setting('app.tenant_id'), :t, :a, CAST(:p AS jsonb))
    """), {"t": event_type, "a": aggregate_id, "p": canonical(payload)})


def _freshness_ok(freshness: dict, max_age_hours: float, now: datetime) -> dict:
    """SM360 informa; TABI juzga con su propio umbral (configurable por empresa)."""
    out = dict(freshness)
    if freshness.get("status") == "FAILED" or not freshness.get("last_sync_at"):
        out["status"] = freshness.get("status") if freshness.get("status") == "FAILED" else "STALE"
        return out
    age = now - datetime.fromisoformat(freshness["last_sync_at"])
    out["status"] = "OK" if timedelta(0) <= age <= timedelta(hours=max_age_hours) else "STALE"
    out["age_hours"] = round(age.total_seconds() / 3600, 1)
    return out


def run_collections(db: Engine, tenant_id: str, metrics: MetricsClient, *, trigger: str = "manual",
                    kill_switch: bool = False, now: datetime | None = None, writer=None) -> dict:
    now = now or datetime.now(timezone.utc)
    actor = f"agent:{cobranzas.AGENT_CODE}@{cobranzas.AGENT_VERSION}"

    # 1. Configuración y registro de la ejecución
    with tenant_transaction(db, tenant_id) as conn:
        inst = conn.execute(text("""
            SELECT i.agent_instance_id, i.agent_version, i.status, i.rule_params, i.autonomy_level,
                   i.allowed_auto_actions, i.human_owner_email, d.rules, t.max_autonomy, t.currency
              FROM tabi.agent_instances i
              JOIN tabi.agent_definitions d USING (agent_code, agent_version)
              JOIN tabi.tenants t USING (tenant_id)
             WHERE i.agent_code = :c
        """), {"c": cobranzas.AGENT_CODE}).mappings().first()
        if inst is None:
            return {"status": "skipped", "skip_reason": "sin instancia del agente para esta empresa"}
        skip = ("interruptor global activado" if kill_switch
                else f"instancia {inst['status']}" if inst["status"] != "active" else None)
        claimed = conn.execute(text("""
            UPDATE tabi.agent_runs SET status = :st, started_at = now(), attempts = attempts + 1,
                   finished_at = CASE WHEN :st = 'skipped' THEN now() END, skip_reason = :sr
             WHERE agent_instance_id = :i AND status = 'queued'
            RETURNING run_id
        """), {"i": inst["agent_instance_id"], "st": "skipped" if skip else "running", "sr": skip}).scalar()
        try:
            if claimed is not None:  # ejecución encolada por la API (/v1/admin/agents/{id}/runs)
                run_id = str(claimed)
            else:
                with conn.begin_nested():
                    run_id = str(conn.execute(text("""
                        INSERT INTO tabi.agent_runs (tenant_id, agent_instance_id, agent_version, trigger, status,
                                                     started_at, finished_at, attempts, skip_reason)
                        VALUES (current_setting('app.tenant_id'), :i, :v, :tr, :st, now(),
                                CASE WHEN :st = 'skipped' THEN now() END, 1, :sr)
                        RETURNING run_id
                    """), {"i": inst["agent_instance_id"], "v": inst["agent_version"], "tr": trigger,
                           "st": "skipped" if skip else "running", "sr": skip}).scalar_one())
        except IntegrityError:
            return {"status": "skipped", "skip_reason": "ya hay una ejecución activa de este agente"}
        if skip:
            _audit(conn, actor, "agent_run.skipped", "agent_run", run_id, {"reason": skip}, run_id)
            return {"run_id": run_id, "status": "skipped", "skip_reason": skip}

    params = cobranzas.merge_params(inst["rules"], inst["rule_params"])
    try:
        # 2. Datos (solo lectura, fuera de la transacción)
        freshness = _freshness_ok(metrics.freshness(), params["COB-D"]["max_age_hours"], now)
        as_of = date.fromisoformat(freshness["last_snapshot_date"]) if freshness.get("last_snapshot_date") else now.date()
        open_now = open_before = behavior = None
        if freshness["status"] == "OK":
            open_now = metrics.open_items(as_of)
            open_before = metrics.open_items(as_of - timedelta(days=params["COB-R3"]["compare_days"]))
            behavior = metrics.payment_behavior(as_of, params["COB-R2"]["window_days"])
        # 3. Reglas
        candidates = cobranzas.evaluate(params, freshness, open_now, open_before, behavior)
        # 4. Persistencia atómica
        with tenant_transaction(db, tenant_id) as conn:
            summary = _persist(conn, run_id, inst, params, candidates, freshness, as_of, now, actor)
        created = summary.pop("_created")
        # 5. Redacción con IA (docs/08), FUERA de la transacción: si falla, queda el texto de plantilla.
        if writer is not None and created:
            summary["actions_written_by_ai"] = _write_actions(db, tenant_id, writer, created, run_id, data_as_of=as_of)
        return {"run_id": run_id, "status": "succeeded", "as_of": as_of.isoformat(), **summary}
    except Exception as exc:  # noqa: BLE001 - toda falla queda registrada en la ejecución
        error = str(exc) if isinstance(exc, MetricsUnavailable) else type(exc).__name__
        log.exception("ejecución fallida")
        with tenant_transaction(db, tenant_id) as conn:
            conn.execute(text("UPDATE tabi.agent_runs SET status = 'failed', finished_at = now(), error = :e "
                              "WHERE run_id = :r"), {"e": error[:500], "r": run_id})
            _audit(conn, actor, "agent_run.failed", "agent_run", run_id, {"error": error[:500]}, run_id)
        return {"run_id": run_id, "status": "failed", "error": error}


def _persist(conn: Connection, run_id: str, inst, params: dict, candidates, freshness: dict,
             as_of: date, now: datetime, actor: str) -> dict:
    tenant_id = conn.execute(text("SELECT current_setting('app.tenant_id')")).scalar_one()
    data_as_of = freshness.get("last_sync_at") or now.isoformat()
    new = updated = 0
    needing_action = []

    for c in candidates:
        key = finding_key(tenant_id, c.rule_id, c.entity_type, c.entity_id)
        current = conn.execute(text(f"""
            SELECT finding_id, severity FROM tabi.findings
             WHERE finding_key = :k AND status NOT IN {CLOSED} FOR UPDATE
        """), {"k": key}).mappings().first()
        severity = c.severity
        if current:
            finding_id = str(current["finding_id"])
            conn.execute(text("""
                UPDATE tabi.findings SET severity = :s, priority_score = :p, impact_potential = :ip,
                       impact_estimated = :ie, current_payload = CAST(:pl AS jsonb), last_observed_at = :now
                 WHERE finding_id = :f
            """), {"s": severity, "p": c.priority_score, "ip": c.impact_potential, "ie": c.impact_estimated,
                   "pl": canonical(c.payload), "now": now, "f": finding_id})
            updated += 1
            if cobranzas.SEVERITY_ORDER.index(severity) > cobranzas.SEVERITY_ORDER.index(current["severity"]):
                _event(conn, "finding.escalated", finding_id, {"from": current["severity"], "to": severity})
        else:
            previous = conn.execute(text(f"""
                SELECT finding_id FROM tabi.findings
                 WHERE finding_key = :k AND status IN {CLOSED} AND closed_at >= :since
                 ORDER BY closed_at DESC LIMIT 1
            """), {"k": key, "since": now - timedelta(days=params["recurrence_window_days"])}).scalar()
            if previous is not None:  # recurrente: sube un nivel (docs/02 §3.4)
                severity = cobranzas.SEVERITY_ORDER[min(cobranzas.SEVERITY_ORDER.index(severity) + 1, 3)]
            finding_id = str(conn.execute(text("""
                INSERT INTO tabi.findings (finding_key, tenant_id, agent_instance_id, rule_id, business_process,
                       entity_type, entity_id, indicator, severity, priority_score, recurrence_of,
                       resolution_criteria, impact_potential, impact_estimated, currency, impact_method,
                       current_payload, first_detected_at, last_observed_at)
                VALUES (:k, current_setting('app.tenant_id'), :i, :r, 'COLLECTIONS', :et, :eid, :ind, :s, :p, :rec,
                        CAST(:rc AS jsonb), :ip, :ie, :cur, :im, CAST(:pl AS jsonb), :now, :now)
                RETURNING finding_id
            """), {"k": key, "i": inst["agent_instance_id"], "r": c.rule_id, "et": c.entity_type,
                   "eid": c.entity_id, "ind": c.indicator, "s": severity, "p": c.priority_score,
                   "rec": previous, "rc": canonical(c.resolution_criteria), "ip": c.impact_potential,
                   "ie": c.impact_estimated, "cur": inst["currency"], "im": c.impact_method,
                   "pl": canonical(c.payload), "now": now}).scalar_one())
            new += 1
            _event(conn, "finding.created", finding_id, {"rule_id": c.rule_id, "entity_id": c.entity_id,
                                                         "severity": severity, "recurrent": previous is not None})
            _audit(conn, actor, "finding.created", "finding", finding_id,
                   {"rule_id": c.rule_id, "entity_type": c.entity_type, "entity_id": c.entity_id,
                    "severity": severity}, run_id)

        conn.execute(text("""
            INSERT INTO tabi.finding_observations (tenant_id, finding_id, run_id, data_as_of, observed_value,
                   expected_value, deviation, severity, payload)
            VALUES (current_setting('app.tenant_id'), :f, :r, :d, :o, :e, :dv, :s, CAST(:pl AS jsonb))
        """), {"f": finding_id, "r": run_id, "d": data_as_of, "o": c.observed_value, "e": c.expected_value,
               "dv": (c.observed_value - c.expected_value) if c.observed_value is not None
                     and c.expected_value is not None else None,
               "s": severity, "pl": canonical(c.payload)})
        for ev in c.evidence:
            conn.execute(text("""
                INSERT INTO tabi.evidence (evidence_id, tenant_id, finding_id, run_id, source, reference, as_of,
                                           "values", payload_sha256)
                VALUES (:id, current_setting('app.tenant_id'), :f, :r, :src, :ref, :d, CAST(:v AS jsonb), :h)
            """), {"id": ev["evidence_id"], "f": finding_id, "r": run_id, "src": ev["source"],
                   "ref": ev["reference"], "d": data_as_of, "v": canonical(ev["values"]),
                   "h": sha256_hex(canonical(ev["values"]))})

        # Ciclo de acción (docs/06 §4): 1 + verificaciones que dejaron el problema abierto
        # (PARTIALLY_RESOLVED o PERSISTENT). Cada ciclo admite a lo sumo una acción.
        n_actions, cycle = conn.execute(text("""
            SELECT (SELECT count(*) FROM tabi.actions WHERE finding_id = :f),
                   1 + (SELECT count(*) FROM tabi.verifications WHERE finding_id = :f
                         AND outcome IN ('PARTIALLY_RESOLVED', 'PERSISTENT'))
        """), {"f": finding_id}).one()
        proposal = cobranzas.action_for(c)
        if proposal and n_actions < cycle:
            needing_action.append((c, severity, finding_id, proposal, cycle))

    # Acciones: el responsable tiene como máximo N acciones abiertas (docs/02 §6.1), las de mayor prioridad.
    open_for_owner = conn.execute(text("""
        SELECT count(*) FROM tabi.actions
         WHERE owner_email = :o AND status IN ('PROPOSED','APPROVED','DISPATCHED','PENDING','IN_PROGRESS','OVERDUE')
    """), {"o": inst["human_owner_email"]}).scalar_one()
    room = max(params["top_n_actions_per_run"] - open_for_owner, 0)
    needing_action.sort(key=lambda x: -x[0].priority_score)
    proposed = 0
    created: list = []
    autonomy = min(inst["autonomy_level"], inst["max_autonomy"])
    for c, severity, finding_id, proposal, cycle in needing_action[:room]:
        template = proposal["action_template"]
        auto = (autonomy >= 3 and not proposal["external_effect"]
                and template in (inst["allowed_auto_actions"] or []))
        due = as_of + timedelta(days=params["due_days_by_severity"][severity])
        payload = {"title": proposal["title"], "description": proposal["description"], "finding_id": finding_id,
                   "rule_id": c.rule_id, "entity_type": c.entity_type, "entity_id": c.entity_id,
                   "severity": severity, "evidence_refs": [e["evidence_id"] for e in c.evidence],
                   "data_as_of": data_as_of, "agent_version": cobranzas.AGENT_VERSION,
                   "generated_by": "template"}
        action_id = conn.execute(text("""
            INSERT INTO tabi.actions (action_key, tenant_id, finding_id, action_template, kind, external_effect,
                   status, autonomy_level, requires_approval, owner_email, due_date, payload)
            VALUES (:k, current_setting('app.tenant_id'), :f, :t, :kind, :ext, :st, :al, :ra, :o, :due,
                    CAST(:pl AS jsonb))
            ON CONFLICT (tenant_id, action_key) DO NOTHING
            RETURNING action_id
        """), {"k": action_key(finding_id, template, cycle), "f": finding_id, "t": template, "kind": proposal["kind"],
               "ext": proposal["external_effect"], "st": "APPROVED" if auto else "PROPOSED", "al": autonomy,
               "ra": not auto, "o": inst["human_owner_email"], "due": due, "pl": canonical(payload)}).scalar()
        if action_id is None:
            continue
        action_id = str(action_id)
        proposed += 1
        created.append((action_id, c, template))
        conn.execute(text("""
            INSERT INTO tabi.action_events (tenant_id, action_id, event_type, actor, occurred_at, data)
            VALUES (current_setting('app.tenant_id'), :a, 'action.proposed', :actor, :now, CAST(:d AS jsonb))
        """), {"a": action_id, "actor": actor, "now": now, "d": canonical({"template": template})})
        if auto:
            conn.execute(text("""
                INSERT INTO tabi.approvals (tenant_id, action_id, decision, decided_by, policy_ref)
                VALUES (current_setting('app.tenant_id'), :a, 'AUTO_APPROVE', :actor, :pol)
            """), {"a": action_id, "actor": actor, "pol": f"autonomy:{autonomy}:{template}"})
        _event(conn, "action.approved" if auto else "action.proposed", action_id,
               {"finding_id": finding_id, "template": template, "requires_approval": not auto})
        _audit(conn, actor, "action.proposed", "action", action_id,
               {"template": template, "finding_id": finding_id, "auto_approved": auto}, run_id)

    conn.execute(text("""
        UPDATE tabi.agent_runs SET status = 'succeeded', finished_at = now(), data_as_of = :d,
               findings_new = :n, findings_updated = :u, actions_proposed = :a
         WHERE run_id = :r
    """), {"d": data_as_of, "n": new, "u": updated, "a": proposed, "r": run_id})
    summary = {"findings_new": new, "findings_updated": updated, "actions_proposed": proposed,
               "freshness": freshness["status"], "rules": sorted({c.rule_id for c in candidates})}
    _audit(conn, actor, "agent_run.completed", "agent_run", run_id, summary, run_id)
    return {**summary, "_created": created}


def action_facts(c, template: str, as_of: date) -> dict:
    """Hechos de una acción para la IA: lista blanca por regla, SIN nombres, códigos, correos ni vendedores."""
    p = c.payload
    base = {"regla": c.rule_id, "severidad": c.severity, "plantilla_accion": template, "fecha_datos": as_of.isoformat(),
            "evidencias": [e["evidence_id"] for e in c.evidence][:20]}
    if c.rule_id == "COB-R1":
        base.update({"saldo_vencido": cobranzas.clp(p["overdue_amount"]), "documentos_vencidos": p["documents"],
                     "max_dias_atraso": p["max_days_overdue"], "peor_tramo": p["worst_bucket"],
                     "factor_deterioro": p["deterioration_factor"], "umbral_regla": cobranzas.clp(p["threshold"])})
    elif c.rule_id == "COB-R2":
        base.update({"atraso_promedio_anterior_dias": c.expected_value, "atraso_promedio_actual_dias": c.observed_value,
                     "documentos_pagados_ventana": p.get("docs_paid_current_window"),
                     "saldo_vencido": cobranzas.clp(p.get("overdue_amount_now") or 0)})
    elif c.rule_id == "COB-R3":
        base.update({"porcentaje_vencido": c.observed_value, "umbral_porcentaje": c.expected_value,
                     "saldo_vencido_empresa": cobranzas.clp(p["totals"]["overdue_amount"])})
    return base


def _write_actions(db: Engine, tenant_id: str, writer, created, run_id: str, data_as_of: date) -> int:
    n = 0
    for action_id, c, template in created:
        res = writer.action_text(action_facts(c, template, data_as_of),
                                 c.payload.get("customer_name") if c.entity_type == "CUSTOMER" else None, run_id)
        if res is None:
            continue
        causes = "\n".join(f"- ({'hipótesis' if x['type'] == 'hipotesis' else 'evidencia'}) {x['text']}"
                           for x in res["possible_causes"])
        description = (res["justification"] + (f"\n\nPosibles causas:\n{causes}" if causes else "")
                       + f"\n\nConfianza: {res['confidence']}. Texto redactado con IA ({res['generated_by']}); "
                         "las cifras las calculó TABI.")
        with tenant_transaction(db, tenant_id) as conn:
            done = conn.execute(text("""
                UPDATE tabi.actions
                   SET payload = payload || jsonb_build_object('template_text', jsonb_build_object(
                                 'title', payload->'title', 'description', payload->'description'))
                                 || CAST(:p AS jsonb),
                       version = version + 1, updated_at = clock_timestamp()
                 WHERE action_id = :a AND status IN ('PROPOSED', 'APPROVED') AND external_task_id IS NULL
                   AND payload->>'generated_by' = 'template'
            """), {"a": action_id, "p": canonical({
                "title": res["title"][:150], "description": description[:4000], "generated_by": res["generated_by"],
                "ai": {"confidence": res["confidence"],
                                               "possible_causes": res["possible_causes"]}})}).rowcount
            if done:
                _audit(conn, res["generated_by"], "action.text_written", "action", action_id,
                       {"generated_by": res["generated_by"], "confidence": res["confidence"]}, run_id)
                n += 1
    return n
