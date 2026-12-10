"""Motor de verificación (Fase 3a, docs/06-motor-verificacion.md, ADR-011).

Después de un período de observación comprueba con datos de SM360 si el problema de un hallazgo
`PENDING_VERIFICATION` realmente cambió. Cálculo determinista, sin IA, solo lectura de SM360.

Criterio conservador (ADR-011): en COB-R1 solo cuenta como cobro lo que SM360 confirma
(abono parcial o documento cerrado como PAID). Anulaciones salen de la base; cierres UNKNOWN
(p. ej. notas de crédito, brecha B7) no cuentan y, si deciden el resultado, el hallazgo queda
NOT_VERIFIABLE para revisión humana.
"""

import json
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import Connection, Engine, text

from tabi.agents import cobranzas
from tabi.agents.engine import _freshness_ok
from tabi.agents.metrics_client import MetricsClient, MetricsUnavailable
from tabi.agents.overdue import tenant_today
from tabi.db import tenant_transaction

log = logging.getLogger("tabi.verifier")
ACTOR = "system:verifier"
DEFAULTS = {"observation_days": {"COB-R1": 14, "COB-R2": 30, "COB-R3": 30, "COB-D": 1},
            "max_attempts": 7}
OPEN_OUTCOMES = ("PARTIALLY_RESOLVED", "PERSISTENT")       # el hallazgo sigue abierto: nuevo ciclo de acción
CLOSING_OUTCOMES = ("RESOLVED", "NOT_VERIFIABLE")


@dataclass
class Outcome:
    outcome: str
    baseline: float | None = None
    observed: float | None = None
    verified_impact: float | None = None
    detail: dict = field(default_factory=dict)


def _grade(pct: float, resolved: float, partial: float) -> str:
    return "RESOLVED" if pct >= resolved else "PARTIALLY_RESOLVED" if pct >= partial else "PERSISTENT"


# ------------------------------------------------------------------ reglas puras
def verify_r1(criteria: dict, baseline_amounts: dict[int, float], status: list[dict]) -> Outcome:
    """Deuda vencida de un cliente: cuánto de los documentos del hallazgo se cobró de verdad."""
    by_entry = {int(s["doc_entry"]): s for s in status}
    docs, recovered, cancelled, unknown, remaining, missing = [], 0.0, 0.0, 0.0, 0.0, []
    for d in criteria["documents"]:
        entry = int(d["doc_entry"])
        base = float(baseline_amounts.get(entry, 0.0))
        s = by_entry.get(entry)
        if s is None or not s["found"] or entry not in baseline_amounts:
            missing.append(entry)
            docs.append({"doc_entry": entry, "baseline": base, "result": "NOT_FOUND"})
            continue
        now_amt, reason = float(s["open_amount"]), s.get("closed_reason")
        if reason == "PAID":
            got, kind = base, "PAID"
        elif reason == "CANCELLED":
            cancelled += base
            got, kind = 0.0, "CANCELLED"
        elif reason == "UNKNOWN":
            unknown += base
            got, kind = 0.0, "UNKNOWN"
        else:
            got, kind = max(base - now_amt, 0.0), ("PARTIAL_PAYMENT" if now_amt < base else "OPEN")
            remaining += now_amt
        recovered += got
        docs.append({"doc_entry": entry, "baseline": base, "open_now": now_amt, "recovered": got, "result": kind})

    baseline = float(criteria["baseline_overdue"])
    effective = baseline - cancelled                      # una factura anulada no era deuda cobrable
    detail = {"documents": docs, "cancelled": cancelled, "unknown": unknown, "recovered": recovered,
              "effective_baseline": effective}
    if missing:
        return Outcome("NOT_VERIFIABLE", baseline, remaining, None, {**detail, "reason": "documentos no encontrados",
                                                                   "missing": missing})
    if effective <= 0:
        return Outcome("NOT_VERIFIABLE", baseline, remaining, None, {**detail, "reason": "todos los documentos fueron anulados"})
    res, par = criteria["resolved_if_reduction_pct_gte"], criteria["partial_if_reduction_pct_gte"]
    pct = round(100 * recovered / effective, 2)
    pct_if_unknown_paid = round(100 * (recovered + unknown) / effective, 2)
    detail.update(reduction_pct=pct, reduction_pct_if_unknown_paid=pct_if_unknown_paid)
    grade = _grade(pct, res, par)
    if unknown and _grade(pct_if_unknown_paid, res, par) != grade:
        return Outcome("NOT_VERIFIABLE", baseline, remaining, round(recovered, 2),
                       {**detail, "reason": "cierres sin causa conocida (posible nota de crédito) deciden el resultado"})
    return Outcome(grade, baseline, remaining, round(recovered, 2), detail)


def verify_r2(criteria: dict, behavior: dict | None, min_docs: int) -> Outcome:
    """Deterioro de pago: ¿volvió el atraso promedio al nivel anterior?"""
    base, target = float(criteria["baseline_avg_days_late"]), float(criteria["target_avg_days_late"])
    cur = behavior.get("avg_days_late_current_window") if behavior else None
    paid = behavior.get("docs_paid_current_window", 0) if behavior else 0
    detail = {"window_days": criteria.get("window_days"), "docs_paid": paid, "target": target}
    if cur is None or paid < min_docs:
        return Outcome("NOT_VERIFIABLE", base, cur, None, {**detail, "reason": "pocos pagos en la ventana"})
    cur = float(cur)
    if cur <= target:
        grade = "RESOLVED"
    elif cur <= base - (base - target) / 2:
        grade = "PARTIALLY_RESOLVED"
    else:
        grade = "PERSISTENT"
    return Outcome(grade, base, cur, None, detail)


def verify_r3(criteria: dict, totals: dict) -> Outcome:
    """Cartera de la empresa: % vencido bajo el umbral y tramo >60 días que no crece."""
    over60 = float(totals["by_bucket"].get("61-90", 0) + totals["by_bucket"].get(">90", 0))
    pct_ok = float(totals["overdue_pct"]) <= float(criteria["max_overdue_pct"])
    over60_ok = over60 <= float(criteria["baseline_over60"])
    grade = "RESOLVED" if pct_ok and over60_ok else "PARTIALLY_RESOLVED" if pct_ok or over60_ok else "PERSISTENT"
    return Outcome(grade, float(criteria["baseline_over60"]), over60, None,
                   {"overdue_pct": totals["overdue_pct"], "max_overdue_pct": criteria["max_overdue_pct"],
                    "pct_ok": pct_ok, "over60_ok": over60_ok})


def verify_d(freshness_status: str) -> Outcome:
    return Outcome("RESOLVED" if freshness_status == "OK" else "PERSISTENT", detail={"freshness": freshness_status})


# ------------------------------------------------------------------ orquestación
def _jsonb(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _params(conn: Connection) -> dict:
    row = conn.execute(text("""
        SELECT d.rules, i.rule_params FROM tabi.agent_instances i
          JOIN tabi.agent_definitions d USING (agent_code, agent_version) WHERE i.agent_code = :c
    """), {"c": cobranzas.AGENT_CODE}).mappings().first()
    params = cobranzas.merge_params(row["rules"], row["rule_params"]) if row else {}
    ver = params.get("verification") or {}
    return {**params, "verification": {"observation_days": {**DEFAULTS["observation_days"],
                                                            **ver.get("observation_days", {})},
                                       "max_attempts": ver.get("max_attempts", DEFAULTS["max_attempts"])}}


def schedule(conn: Connection, params: dict, now: datetime) -> int:
    """Programa una verificación por cada hallazgo PENDING_VERIFICATION que no tenga una pendiente.

    El período de observación se cuenta desde que la acción quedó EXECUTED (evento de dominio);
    si no hay rastro de ese evento, desde hoy.
    """
    today = tenant_today(conn, now)
    rows = conn.execute(text("""
        SELECT f.finding_id, f.rule_id,
               (SELECT max(e.created_at) FROM tabi.domain_events e
                  JOIN tabi.actions a ON a.action_id = e.aggregate_id
                 WHERE a.finding_id = f.finding_id AND e.payload->>'action_status' = 'EXECUTED') AS executed_at
          FROM tabi.findings f
         WHERE f.status = 'PENDING_VERIFICATION'
           AND NOT EXISTS (SELECT 1 FROM tabi.verifications v WHERE v.finding_id = f.finding_id AND v.executed_at IS NULL)
    """)).mappings().all()
    days = params["verification"]["observation_days"]
    n = 0
    for r in rows:
        start = tenant_today(conn, r["executed_at"]) if r["executed_at"] else today
        n += conn.execute(text("""
            INSERT INTO tabi.verifications (tenant_id, finding_id, rule_id, scheduled_for)
            VALUES (current_setting('app.tenant_id'), :f, :r, :d)
            ON CONFLICT (finding_id) WHERE executed_at IS NULL DO NOTHING
        """), {"f": r["finding_id"], "r": r["rule_id"], "d": start + timedelta(days=days.get(r["rule_id"], 14))}).rowcount
    return n


def _evidence_baseline(conn: Connection, finding_id) -> dict[int, float]:
    """Saldo de cada documento en la PRIMERA observación del hallazgo (la línea base)."""
    rows = conn.execute(text("""
        SELECT DISTINCT ON (evidence_id) ("values"->>'doc_entry')::int AS doc_entry,
               ("values"->>'open_amount')::numeric AS open_amount
          FROM tabi.evidence WHERE finding_id = :f AND evidence_id LIKE 'doc:%'
         ORDER BY evidence_id, as_of
    """), {"f": finding_id}).mappings().all()
    return {r["doc_entry"]: float(r["open_amount"]) for r in rows}


def _evaluate(conn: Connection, metrics: MetricsClient, params: dict, f, as_of: date, freshness: dict) -> Outcome:
    crit = f["resolution_criteria"]
    if f["rule_id"] == "COB-R1":
        status = metrics.documents_status(as_of, [int(d["doc_entry"]) for d in crit["documents"]])
        return verify_r1(crit, _evidence_baseline(conn, f["finding_id"]), status["items"])
    if f["rule_id"] == "COB-R2":
        b = metrics.customer_behavior(as_of, int(crit["window_days"]), f["entity_id"])
        return verify_r2(crit, b, int(params["COB-R2"]["min_docs"]))
    if f["rule_id"] == "COB-R3":
        return verify_r3(crit, metrics.totals(as_of)["totals"])
    if f["rule_id"] == "COB-D":
        return verify_d(freshness["status"])
    return Outcome("NOT_VERIFIABLE", detail={"reason": f"regla sin criterio de verificación: {f['rule_id']}"})


def _finish(conn: Connection, v, f, o: Outcome, data_as_of, now: datetime) -> None:
    conn.execute(text("""
        UPDATE tabi.verifications
           SET executed_at = :now, data_as_of = :d, baseline = :b, observed = :o, outcome = :oc,
               verified_impact = :vi, detail = CAST(:dt AS jsonb), attempts = attempts + 1, last_attempt_on = :today
         WHERE verification_id = :v AND executed_at IS NULL
    """), {"now": now, "d": data_as_of, "b": o.baseline, "o": o.observed, "oc": o.outcome, "vi": o.verified_impact,
           "dt": _jsonb(o.detail), "today": tenant_today(conn, now), "v": v["verification_id"]})
    closing = o.outcome in CLOSING_OUTCOMES
    conn.execute(text("""
        UPDATE tabi.findings
           SET status = :s, impact_verified = COALESCE(:vi, impact_verified),
               closed_at = CASE WHEN :c THEN :now END, closed_by = CASE WHEN :c THEN :actor END,
               close_reason = CASE WHEN :c THEN :r END
         WHERE finding_id = :f AND status = 'PENDING_VERIFICATION'
    """), {"s": o.outcome, "vi": o.verified_impact, "c": closing, "now": now, "actor": ACTOR,
           "r": f"verificación: {o.outcome}" + (f" ({o.detail['reason']})" if o.detail.get("reason") else ""),
           "f": f["finding_id"]})
    payload = _jsonb({"verification_id": v["verification_id"], "rule_id": f["rule_id"], "outcome": o.outcome,
                      "baseline": o.baseline, "observed": o.observed, "verified_impact": o.verified_impact,
                      "data_as_of": data_as_of, "reason": o.detail.get("reason")})
    conn.execute(text("""
        INSERT INTO tabi.domain_events (tenant_id, event_type, aggregate_id, payload)
        VALUES (current_setting('app.tenant_id'), 'finding.verified', :f, CAST(:p AS jsonb))
    """), {"f": f["finding_id"], "p": payload})
    conn.execute(text("""
        INSERT INTO tabi.audit_log (tenant_id, actor, action, object_type, object_id, after)
        VALUES (current_setting('app.tenant_id'), :a, 'finding.verified', 'finding', :f, CAST(:p AS jsonb))
    """), {"a": ACTOR, "f": str(f["finding_id"]), "p": payload})


def run_verifications(db: Engine, tenant_id: str, metrics: MetricsClient, *, kill_switch: bool = False,
                      now: datetime | None = None) -> dict:
    """Programa y ejecuta las verificaciones vencidas de una empresa. Idempotente; seguro de repetir."""
    if kill_switch:
        return {"status": "skipped", "skip_reason": "interruptor global activado"}
    now = now or datetime.now(timezone.utc)
    with tenant_transaction(db, tenant_id) as conn:
        params = _params(conn)
        if not params.get("COB-D"):
            return {"status": "skipped", "skip_reason": "sin instancia del agente para esta empresa"}
        scheduled = schedule(conn, params, now)
        today = tenant_today(conn, now)
        due = conn.execute(text("""
            SELECT v.verification_id FROM tabi.verifications v JOIN tabi.findings f USING (finding_id)
             WHERE v.executed_at IS NULL AND v.scheduled_for <= :t AND f.status = 'PENDING_VERIFICATION'
               AND (v.last_attempt_on IS NULL OR v.last_attempt_on < :t)
             ORDER BY v.scheduled_for, v.verification_id
        """), {"t": today}).scalars().all()
    summary = {"status": "succeeded", "scheduled": scheduled, "due": len(due), "verified": 0, "postponed": 0,
               "outcomes": {}}
    if not due:
        return summary

    try:
        freshness = _freshness_ok(metrics.freshness(), params["COB-D"]["max_age_hours"], now)
    except MetricsUnavailable as exc:
        freshness = {"status": "UNAVAILABLE", "error": str(exc)}
    as_of = date.fromisoformat(freshness["last_snapshot_date"]) if freshness.get("last_snapshot_date") else None
    max_attempts = int(params["verification"]["max_attempts"])

    for vid in due:
        with tenant_transaction(db, tenant_id) as conn:
            v = conn.execute(text("""
                SELECT verification_id, finding_id, attempts FROM tabi.verifications
                 WHERE verification_id = :v AND executed_at IS NULL FOR UPDATE SKIP LOCKED
            """), {"v": vid}).mappings().first()
            if v is None:
                continue
            f = conn.execute(text("""
                SELECT finding_id, rule_id, entity_id, resolution_criteria FROM tabi.findings
                 WHERE finding_id = :f AND status = 'PENDING_VERIFICATION'
            """), {"f": v["finding_id"]}).mappings().first()
            if f is None:
                continue
            outcome, reason = None, None
            if freshness["status"] != "OK" and f["rule_id"] != "COB-D":
                reason = f"datos de SM360 no confiables ({freshness['status']})"
            else:
                try:
                    outcome = _evaluate(conn, metrics, params, f, as_of, freshness)
                except MetricsUnavailable as exc:
                    reason = f"SM360 no disponible: {exc}"
            if outcome is None:
                if v["attempts"] + 1 >= max_attempts:
                    outcome = Outcome("NOT_VERIFIABLE", detail={"reason": f"sin datos confiables tras {max_attempts} "
                                                                          f"intentos: {reason}"})
                else:
                    conn.execute(text("""
                        UPDATE tabi.verifications SET attempts = attempts + 1, last_attempt_on = :t,
                               detail = CAST(:d AS jsonb) WHERE verification_id = :v
                    """), {"t": today, "d": _jsonb({"last_postpone_reason": reason}), "v": vid})
                    summary["postponed"] += 1
                    continue
            _finish(conn, v, f, outcome, freshness.get("last_sync_at"), now)
            summary["verified"] += 1
            summary["outcomes"][outcome.outcome] = summary["outcomes"].get(outcome.outcome, 0) + 1
    return summary
