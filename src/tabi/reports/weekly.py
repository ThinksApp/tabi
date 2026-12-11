"""Informe ejecutivo semanal (Fase 3b, docs/07-informe-ejecutivo.md).

Cifras deterministas: consultas a la base de TABI (con RLS) y a la Metrics API de SM360. La IA no
interviene aquí (Fase 3c solo redactará sobre estas cifras). Impacto verificado, estimado y
potencial se calculan y muestran por separado; el titular es siempre el verificado (ADR-011).
"""

import hashlib
import html
import json
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, Engine, text

from tabi.agents import cobranzas
from tabi.agents.engine import _freshness_ok
from tabi.agents.metrics_client import MetricsClient, MetricsUnavailable
from tabi.db import tenant_transaction

ACTOR = "system:report"
REPORT_HOUR = 8                      # lunes 08:00 hora de la empresa
OPEN_FINDING = ("OPEN", "IN_PROGRESS", "PENDING_VERIFICATION", "PARTIALLY_RESOLVED", "PERSISTENT")
IN_COURSE = ("APPROVED", "DISPATCHED", "PENDING", "IN_PROGRESS")
SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW")


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def previous_week(today: date) -> tuple[date, date]:
    """Lunes a domingo de la semana anterior a `today`."""
    monday = today - timedelta(days=today.weekday())
    return monday - timedelta(days=7), monday - timedelta(days=1)


def _tenant(conn: Connection) -> dict:
    return dict(conn.execute(text("""
        SELECT tenant_id, legal_name, currency, timezone FROM tabi.tenants
         WHERE tenant_id = current_setting('app.tenant_id')
    """)).mappings().one())


def _num(v) -> float:
    return float(v) if v is not None else 0.0


# ------------------------------------------------------------------ cifras
def _portfolio(metrics: MetricsClient | None, start: date, end: date, now: datetime, max_age_hours: float) -> dict:
    if metrics is None:
        return {"available": False, "reason": "sin conexión a SM360 configurada para esta empresa"}
    try:
        fresh = _freshness_ok(metrics.freshness(), max_age_hours, now)
        if fresh["status"] != "OK":
            return {"available": False, "reliable": False, "freshness": fresh["status"],
                    "data_as_of": fresh.get("last_sync_at"), "reason": "datos de SM360 no confiables"}
        last = date.fromisoformat(fresh["last_snapshot_date"])
        close_as_of = min(end, last)
        t_end = metrics.totals(close_as_of)["totals"]
        t_start = metrics.totals(start - timedelta(days=1))["totals"]
    except MetricsUnavailable as exc:
        return {"available": False, "reason": f"SM360 no disponible: {exc}"}

    def over60(t):
        return _num(t["by_bucket"].get("61-90")) + _num(t["by_bucket"].get(">90"))

    ov_end, ov_start = _num(t_end["overdue_amount"]), _num(t_start["overdue_amount"])
    return {"available": True, "reliable": True, "freshness": "OK", "data_as_of": fresh.get("last_sync_at"),
            "as_of_start": (start - timedelta(days=1)).isoformat(), "as_of_end": close_as_of.isoformat(),
            "overdue_amount": ov_end, "overdue_amount_start": ov_start, "overdue_change": round(ov_end - ov_start, 2),
            "overdue_change_pct": round(100 * (ov_end - ov_start) / ov_start, 1) if ov_start else None,
            "overdue_pct": _num(t_end["overdue_pct"]), "overdue_pct_start": _num(t_start["overdue_pct"]),
            "open_amount": _num(t_end["open_amount"]), "over60": over60(t_end), "over60_start": over60(t_start)}


def compute_figures(conn: Connection, metrics: MetricsClient | None, start: date, end: date, now: datetime) -> dict:
    tenant = _tenant(conn)
    tz = ZoneInfo(tenant["timezone"] or "America/Santiago")
    lo = datetime.combine(start, time.min, tz)
    hi = datetime.combine(end + timedelta(days=1), time.min, tz)          # límite exclusivo
    today = now.astimezone(tz).date()
    p = {"lo": lo, "hi": hi}
    rules = conn.execute(text("""
        SELECT d.rules, i.rule_params FROM tabi.agent_instances i
          JOIN tabi.agent_definitions d USING (agent_code, agent_version) WHERE i.agent_code = :c
    """), {"c": cobranzas.AGENT_CODE}).mappings().first()
    params = cobranzas.merge_params(rules["rules"], rules["rule_params"]) if rules else {}
    max_age = (params.get("COB-D") or {}).get("max_age_hours", 36)

    q = lambda sql, extra=None: conn.execute(text(sql), {**p, **(extra or {})})  # noqa: E731

    ver = q("""
        SELECT outcome, count(*) AS n, COALESCE(sum(verified_impact), 0) AS impact
          FROM tabi.verifications WHERE executed_at >= :lo AND executed_at < :hi GROUP BY outcome
    """).mappings().all()
    impact_total = q("SELECT COALESCE(sum(verified_impact), 0) FROM tabi.verifications "
                     "WHERE executed_at IS NOT NULL AND executed_at < :hi").scalar()

    open_sev = dict(q(f"SELECT severity, count(*) FROM tabi.findings WHERE status IN {OPEN_FINDING} "
                      "GROUP BY severity").all())
    est = q(f"""SELECT COALESCE(sum(impact_potential), 0) AS potential, COALESCE(sum(impact_estimated), 0) AS estimated
                  FROM tabi.findings WHERE status IN {OPEN_FINDING}""").mappings().one()

    act = dict(q("SELECT status, count(*) FROM tabi.actions GROUP BY status").all())
    executed = q("""
        SELECT count(DISTINCT e.aggregate_id) FROM tabi.domain_events e
         WHERE e.payload->>'action_status' = 'EXECUTED' AND e.created_at >= :lo AND e.created_at < :hi
    """).scalar()
    rejected = q("SELECT count(*) FROM tabi.approvals WHERE decision = 'REJECT' "
                 "AND decided_at >= :lo AND decided_at < :hi").scalar()
    overdue = q("""
        SELECT a.owner_email, a.due_date, a.payload->>'title' AS title, f.rule_id, f.entity_id,
               f.current_payload->>'customer_name' AS customer_name, a.external_task_id
          FROM tabi.actions a JOIN tabi.findings f USING (finding_id)
         WHERE a.status = 'OVERDUE' ORDER BY a.due_date, a.action_id
    """).mappings().all()
    overdue_list = [{"owner": r["owner_email"], "due_date": r["due_date"].isoformat(),
                     "days_late": (today - r["due_date"]).days, "title": r["title"], "rule_id": r["rule_id"],
                     "entity": r["customer_name"] or r["entity_id"], "task_id": r["external_task_id"]}
                    for r in overdue]

    top = q(f"""
        SELECT f.rule_id, f.entity_id, f.current_payload->>'customer_name' AS customer_name, f.severity, f.status,
               f.impact_potential, f.impact_estimated, f.recurrence_of IS NOT NULL AS recurrent,
               (SELECT a.status FROM tabi.actions a WHERE a.finding_id = f.finding_id
                 ORDER BY a.created_at DESC LIMIT 1) AS action_status,
               (SELECT a.payload->>'title' FROM tabi.actions a WHERE a.finding_id = f.finding_id
                 ORDER BY a.created_at DESC LIMIT 1) AS action_title
          FROM tabi.findings f WHERE f.status IN {OPEN_FINDING}
         ORDER BY f.priority_score DESC NULLS LAST, f.finding_id LIMIT 5
    """).mappings().all()

    not_verifiable = q("""
        SELECT f.rule_id, f.entity_id, f.current_payload->>'customer_name' AS customer_name, f.close_reason
          FROM tabi.findings f WHERE f.status = 'NOT_VERIFIABLE' AND f.closed_at >= :lo AND f.closed_at < :hi
         ORDER BY f.closed_at
    """).mappings().all()
    data_alert = q("SELECT count(*) FROM tabi.findings WHERE rule_id = 'COB-D' "
                   f"AND status IN {OPEN_FINDING}").scalar()

    return {
        "schema": "tabi.weekly_report.v1",
        "tenant": {"id": tenant["tenant_id"], "name": tenant["legal_name"], "currency": tenant["currency"],
                   "timezone": str(tz)},
        "period": {"start": start.isoformat(), "end": end.isoformat()},
        "generated_on": today.isoformat(),
        "portfolio": _portfolio(metrics, start, end, now, max_age),
        "verified": {
            "period_impact": round(sum(_num(r["impact"]) for r in ver), 2),
            "cumulative_impact": round(_num(impact_total), 2),
            "by_outcome": {r["outcome"]: r["n"] for r in ver},
        },
        "findings": {
            "open_by_severity": {s: open_sev.get(s, 0) for s in SEVERITIES},
            "open_total": sum(open_sev.values()),
            "new_in_period": q("SELECT count(*) FROM tabi.findings WHERE first_detected_at >= :lo "
                               "AND first_detected_at < :hi").scalar(),
            "closed_in_period": q("SELECT count(*) FROM tabi.findings WHERE closed_at >= :lo AND closed_at < :hi").scalar(),
            "recurrent_open": q(f"SELECT count(*) FROM tabi.findings WHERE recurrence_of IS NOT NULL "
                                f"AND status IN {OPEN_FINDING}").scalar(),
            "potential_impact_open": round(_num(est["potential"]), 2),
            "estimated_impact_open": round(_num(est["estimated"]), 2),
        },
        "actions": {
            "awaiting_decision": act.get("PROPOSED", 0),
            "in_course": sum(act.get(s, 0) for s in IN_COURSE),
            "overdue": len(overdue_list),
            "executed_in_period": executed,
            "rejected_in_period": rejected,
            "overdue_list": overdue_list,
        },
        "top_priorities": [{"rule_id": r["rule_id"], "entity": r["customer_name"] or r["entity_id"],
                            "severity": r["severity"], "status": r["status"], "recurrent": r["recurrent"],
                            "potential_impact": _num(r["impact_potential"]) if r["impact_potential"] is not None else None,
                            "action_title": r["action_title"], "action_status": r["action_status"]} for r in top],
        "attention": {
            "not_verifiable": [{"rule_id": r["rule_id"], "entity": r["customer_name"] or r["entity_id"],
                                "reason": r["close_reason"]} for r in not_verifiable],
            "data_unreliable": data_alert > 0,
            "overdue_over_7_days": [o for o in overdue_list if o["days_late"] > 7],
        },
    }


# ------------------------------------------------------------------ texto y HTML
def money(v: float | None, currency: str) -> str:
    if v is None:
        return "—"
    s = f"{abs(v):,.0f}".replace(",", ".")
    return f"{'-' if v < 0 else ''}{'$' if currency == 'CLP' else currency + ' '}{s}"


OUTCOME_ES = {"RESOLVED": "resueltos", "PARTIALLY_RESOLVED": "parciales", "PERSISTENT": "persisten",
              "NOT_VERIFIABLE": "no verificables"}
SEV_ES = {"CRITICAL": "Crítica", "HIGH": "Alta", "MEDIUM": "Media", "LOW": "Baja"}
STATUS_ES = {"PROPOSED": "Esperando decisión", "APPROVED": "Aprobada", "DISPATCHED": "Enviada", "PENDING": "Pendiente",
             "IN_PROGRESS": "En curso", "OVERDUE": "Vencida", "EXECUTED": "Ejecutada", "REJECTED": "Rechazada",
             "CANCELLED": "Cancelada", None: "Sin acción"}


def headline(f: dict) -> list[str]:
    """Frases de plantilla, solo con cifras de `f` (la Fase 3c las reemplazará por redacción con IA)."""
    c = f["tenant"]["currency"]
    out = []
    v = f["verified"]
    out.append(f"Impacto verificado de la semana: {money(v['period_impact'], c)} "
               f"(acumulado {money(v['cumulative_impact'], c)}).")
    pf = f["portfolio"]
    if pf.get("available"):
        if pf["overdue_change_pct"] is None:
            out.append(f"Saldo vencido al cierre: {money(pf['overdue_amount'], c)} ({pf['overdue_pct']} % de la cartera).")
        else:
            verbo = "bajó" if pf["overdue_change"] < 0 else "subió" if pf["overdue_change"] > 0 else "se mantuvo"
            out.append(f"El saldo vencido {verbo} {abs(pf['overdue_change_pct'])} % en la semana, a "
                       f"{money(pf['overdue_amount'], c)} ({pf['overdue_pct']} % de la cartera).")
    else:
        out.append(f"Cartera: sin cifras confiables esta semana ({pf.get('reason')}).")
    a = f["actions"]
    out.append(f"{f['findings']['open_total']} hallazgos abiertos; {a['awaiting_decision']} acciones esperan decisión, "
               f"{a['in_course']} en curso y {a['overdue']} vencidas.")
    return out


def render_html(f: dict) -> str:
    e = html.escape
    c = f["tenant"]["currency"]
    pf, v, fi, a = f["portfolio"], f["verified"], f["findings"], f["actions"]

    def table(head, rows):
        if not rows:
            return "<p class='muted'>Sin registros.</p>"
        th = "".join(f"<th>{e(h)}</th>" for h in head)
        trs = "".join("<tr>" + "".join(f"<td>{e(str(x))}</td>" for x in r) + "</tr>" for r in rows)
        return f"<table><thead><tr>{th}</tr></thead><tbody>{trs}</tbody></table>"

    def kpi(label, value, note=""):
        return (f"<div class='kpi'><div class='label'>{e(label)}</div><div class='value'>{e(value)}</div>"
                f"<div class='note'>{e(note)}</div></div>")

    if pf.get("available"):
        cartera = (kpi("Saldo vencido", money(pf["overdue_amount"], c),
                       f"inicio de semana {money(pf['overdue_amount_start'], c)}")
                   + kpi("% vencido", f"{pf['overdue_pct']} %", f"inicio {pf['overdue_pct_start']} %")
                   + kpi("Más de 60 días", money(pf["over60"], c), f"inicio {money(pf['over60_start'], c)}"))
    else:
        cartera = f"<p class='warn'>Sin cifras de cartera confiables: {e(pf.get('reason', ''))}.</p>"
    outcomes = ", ".join(f"{n} {OUTCOME_ES.get(k, k)}" for k, n in sorted(v["by_outcome"].items())) or "ninguna"
    att = f["attention"]
    attention_rows = ([["No verificable", x["entity"], x["reason"]] for x in att["not_verifiable"]]
                      + [["Acción vencida > 7 días", x["entity"], f"{x['days_late']} días · {x['owner']}"]
                         for x in att["overdue_over_7_days"]]
                      + ([["Datos no confiables", "SM360", "revisar la sincronización"]] if att["data_unreliable"] else []))
    nar = f.get("narrative") or {"sentences": headline(f), "generated_by": "template"}
    narrative = nar["sentences"]
    by_ai = nar["generated_by"] != "template"
    narrative_note = ("<p class='muted'>Resumen redactado con IA sobre las cifras de este informe; "
                      "cada número fue comprobado contra ellas.</p>" if by_ai else "")
    footer_text = (f"resumen redactado con IA ({nar['generated_by']})" if by_ai
                   else "resumen de plantilla, sin redacción automática")
    reliable_note = "" if pf.get("available") else " · <strong>datos de cartera no disponibles</strong>"
    return f"""<!DOCTYPE html>
<html lang="es"><head><meta charset="utf-8"><title>Informe semanal TABI · {e(f['tenant']['name'])}</title>
<style>
body{{font-family:system-ui,Segoe UI,Arial,sans-serif;color:#1d2433;max-width:960px;margin:24px auto;padding:0 16px}}
h1{{font-size:22px;margin:0}} h2{{font-size:16px;margin:28px 0 8px;border-bottom:1px solid #dde2ea;padding-bottom:4px}}
.sub,.muted,.note{{color:#5b6475;font-size:13px}} .lead{{background:#f3f6fa;border-radius:8px;padding:12px 16px}}
.lead li{{margin:4px 0}} .kpis{{display:flex;gap:12px;flex-wrap:wrap}}
.kpi{{border:1px solid #dde2ea;border-radius:8px;padding:10px 14px;min-width:180px}}
.kpi .label{{font-size:12px;color:#5b6475}} .kpi .value{{font-size:20px;font-weight:600}}
table{{border-collapse:collapse;width:100%;font-size:13px}} th,td{{text-align:left;padding:6px 8px;border-bottom:1px solid #eef1f5}}
th{{background:#f7f9fb}} .warn{{color:#8a4b00}} footer{{margin-top:32px;font-size:11px;color:#8a92a3}}
@media print{{body{{margin:0}}}}
</style></head><body>
<h1>Informe semanal de cobranza · {e(f['tenant']['name'])}</h1>
<div class="sub">Semana del {e(f['period']['start'])} al {e(f['period']['end'])} · generado el {e(f['generated_on'])}{reliable_note}</div>
<h2>Resumen</h2><ul class="lead">{''.join(f'<li>{e(s)}</li>' for s in narrative)}</ul>{narrative_note}
<h2>Resultado comprobado</h2><div class="kpis">
{kpi('Impacto verificado (semana)', money(v['period_impact'], c), 'solo cobros confirmados por SM360')}
{kpi('Impacto verificado (acumulado)', money(v['cumulative_impact'], c))}
{kpi('Verificaciones de la semana', str(sum(v['by_outcome'].values())), outcomes)}</div>
<h2>Cartera</h2><div class="kpis">{cartera}</div>
<h2>Hallazgos</h2><div class="kpis">
{kpi('Abiertos', str(fi['open_total']), ' · '.join(f"{SEV_ES[s]} {n}" for s, n in fi['open_by_severity'].items()))}
{kpi('Nuevos en la semana', str(fi['new_in_period']))}
{kpi('Cerrados en la semana', str(fi['closed_in_period']))}
{kpi('Recurrentes abiertos', str(fi['recurrent_open']))}</div>
<p class="muted">Saldo en juego de los hallazgos abiertos (potencial): {money(fi['potential_impact_open'], c)} ·
recuperación esperada (estimado): {money(fi['estimated_impact_open'], c)}. Ninguna de estas cifras es un resultado comprobado.</p>
<h2>Acciones</h2><div class="kpis">
{kpi('Esperando decisión', str(a['awaiting_decision']))}{kpi('En curso', str(a['in_course']))}
{kpi('Vencidas', str(a['overdue']))}{kpi('Ejecutadas en la semana', str(a['executed_in_period']))}
{kpi('Rechazadas en la semana', str(a['rejected_in_period']))}</div>
{table(['Responsable', 'Acción', 'Cliente', 'Compromiso', 'Días de atraso', 'Tarea'],
       [[x['owner'], x['title'] or '', x['entity'], x['due_date'], x['days_late'], x['task_id'] or ''] for x in a['overdue_list']])}
<h2>Prioridades</h2>
{table(['Regla', 'Cliente / entidad', 'Severidad', 'En juego', 'Acción', 'Estado de la acción'],
       [[x['rule_id'] + (' (recurrente)' if x['recurrent'] else ''), x['entity'], SEV_ES.get(x['severity'], x['severity']),
         money(x['potential_impact'], c), x['action_title'] or '', STATUS_ES.get(x['action_status'], x['action_status'])]
        for x in f['top_priorities']])}
<h2>Requiere atención humana</h2>
{table(['Tema', 'Cliente / entidad', 'Detalle'], attention_rows)}
<footer>TABI · cifras deterministas calculadas con datos de SM360 y ThinksFlow; {e(footer_text)}.
Esquema {e(f['schema'])}.</footer>
</body></html>"""


def summary_facts(f: dict) -> dict:
    """Hechos del resumen para la IA: solo cifras agregadas y ya formateadas; sin clientes ni personas."""
    c = f["tenant"]["currency"]
    pf, v, fi, a = f["portfolio"], f["verified"], f["findings"], f["actions"]
    out = {"semana": f"{f['period']['start']} al {f['period']['end']}",
           "impacto_verificado_semana": money(v["period_impact"], c),
           "impacto_verificado_acumulado": money(v["cumulative_impact"], c),
           "verificaciones_por_resultado": {OUTCOME_ES.get(k, k): n for k, n in v["by_outcome"].items()},
           "hallazgos_abiertos": fi["open_total"],
           "hallazgos_abiertos_por_severidad": {SEV_ES[k]: n for k, n in fi["open_by_severity"].items()},
           "hallazgos_nuevos_semana": fi["new_in_period"], "hallazgos_cerrados_semana": fi["closed_in_period"],
           "saldo_en_juego_potencial_no_comprobado": money(fi["potential_impact_open"], c),
           "acciones_esperando_decision": a["awaiting_decision"], "acciones_en_curso": a["in_course"],
           "acciones_vencidas": a["overdue"], "acciones_ejecutadas_semana": a["executed_in_period"],
           "acciones_rechazadas_semana": a["rejected_in_period"],
           "casos_no_verificables_semana": len(f["attention"]["not_verifiable"]),
           "datos_poco_confiables": f["attention"]["data_unreliable"]}
    if pf.get("available"):
        out.update({"saldo_vencido_cierre": money(pf["overdue_amount"], c),
                    "saldo_vencido_inicio": money(pf["overdue_amount_start"], c),
                    "variacion_saldo_vencido_pct": pf["overdue_change_pct"],
                    "porcentaje_vencido_cartera": pf["overdue_pct"]})
    else:
        out["cartera"] = "sin cifras confiables esta semana"
    return out


# ------------------------------------------------------------------ orquestación
def generate(db: Engine, tenant_id: str, metrics: MetricsClient | None, *, period_start: date | None = None,
             now: datetime | None = None, kill_switch: bool = False, actor: str = ACTOR, writer=None) -> dict:
    """Genera (o regenera como versión nueva) el informe semanal de una empresa."""
    if kill_switch:
        return {"status": "skipped", "skip_reason": "interruptor global activado"}
    now = now or datetime.now(timezone.utc)
    with tenant_transaction(db, tenant_id) as conn:
        tz = ZoneInfo(_tenant(conn)["timezone"] or "America/Santiago")
        if period_start is None:
            start, end = previous_week(now.astimezone(tz).date())
        else:
            start = period_start - timedelta(days=period_start.weekday())
            end = start + timedelta(days=6)
        figures = compute_figures(conn, metrics, start, end, now)
    # Resumen: plantilla siempre disponible; la IA (docs/08) solo la reemplaza si pasa todos los controles.
    sentences = writer.report_summary(summary_facts(figures)) if writer is not None else None
    figures["narrative"] = ({"sentences": sentences, "generated_by": writer.label} if sentences
                            else {"sentences": headline(figures), "generated_by": "template"})
    with tenant_transaction(db, tenant_id) as conn:
        body = canonical(figures)
        sha = hashlib.sha256(body.encode()).hexdigest()
        version = 1 + conn.execute(text("""
            SELECT COALESCE(max(version), 0) FROM tabi.reports WHERE kind = 'WEEKLY' AND period_start = :s
        """), {"s": start}).scalar_one()
        report_id = conn.execute(text("""
            INSERT INTO tabi.reports (tenant_id, period_start, period_end, version, data_as_of, data_reliable,
                                      figures, figures_sha256, html, generated_by)
            VALUES (current_setting('app.tenant_id'), :s, :e, :v, :d, :r, CAST(:f AS jsonb), :h, :html, :by)
            RETURNING report_id
        """), {"s": start, "e": end, "v": version, "d": figures["portfolio"].get("data_as_of"),
               "r": bool(figures["portfolio"].get("available")), "f": body, "h": sha, "html": render_html(figures),
               "by": actor}).scalar_one()
        after = {"period_start": start.isoformat(), "version": version, "figures_sha256": sha}
        conn.execute(text("""
            INSERT INTO tabi.audit_log (tenant_id, actor, action, object_type, object_id, after)
            VALUES (current_setting('app.tenant_id'), :a, 'report.generated', 'report', :r, CAST(:af AS jsonb))
        """), {"a": actor, "r": str(report_id), "af": canonical(after)})
        conn.execute(text("""
            INSERT INTO tabi.domain_events (tenant_id, event_type, aggregate_id, payload)
            VALUES (current_setting('app.tenant_id'), 'report.generated', :r, CAST(:p AS jsonb))
        """), {"r": report_id, "p": canonical(after)})
    return {"status": "succeeded", "report_id": str(report_id), **after}


def is_due(conn: Connection, now: datetime | None = None) -> bool:
    """Desde el lunes 08:00 locales, si aún no existe el informe de la semana anterior.

    Si el worker estuvo detenido el lunes, lo genera apenas vuelva durante esa semana.
    """
    now = now or datetime.now(timezone.utc)
    local = now.astimezone(ZoneInfo(_tenant(conn)["timezone"] or "America/Santiago"))
    if local.weekday() == 0 and local.hour < REPORT_HOUR:
        return False
    start, _ = previous_week(local.date())
    return conn.execute(text("SELECT NOT EXISTS (SELECT 1 FROM tabi.reports WHERE kind = 'WEEKLY' "
                             "AND period_start = :s)"), {"s": start}).scalar_one()
