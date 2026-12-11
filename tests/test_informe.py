"""Informe ejecutivo semanal (Fase 3b, docs/07-informe-ejecutivo.md)."""

import hashlib
import json
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from tabi.agents.metrics_client import MetricsClient, MetricsUnavailable
from tabi.db import tenant_transaction
from tabi.reports import weekly

T, OTRA = "demo-informe", "demo-informe-b"
# Semana del lunes 2026-12-07 al domingo 2026-12-13; se genera el lunes 14 a las 09:00 de Santiago (12:00 UTC).
START, END = date(2026, 12, 7), date(2026, 12, 13)
NOW = datetime(2026, 12, 14, 12, tzinfo=timezone.utc)
DENTRO = datetime(2026, 12, 10, 15, tzinfo=timezone.utc)
FUERA = datetime(2026, 12, 3, 15, tzinfo=timezone.utc)
# Domingo 13 a las 23:59 en Santiago (UTC-3) = lunes 14 02:59 UTC: debe contar en la semana.
BORDE = datetime(2026, 12, 14, 2, 59, tzinfo=timezone.utc)


class FakeSM360:
    def __init__(self, fresh=True):
        self.fresh = fresh

    def fetch(self, path, params):
        if path == "/v1/collections/freshness":
            last = NOW - timedelta(hours=3 if self.fresh else 80)
            return {"status": "OK", "last_sync_at": last.isoformat(), "last_snapshot_date": "2026-12-13"}
        if path == "/v1/collections/open-items":
            inicio = params["as_of"] == "2026-12-06"
            ov = 10_000_000 if inicio else 8_000_000
            return {"totals": {"open_amount": 40_000_000, "overdue_amount": ov, "overdue_pct": round(100 * ov / 4e7, 2),
                               "by_bucket": {"61-90": 1_000_000, ">90": 2_000_000 if inicio else 1_500_000}},
                    "items": [], "next_cursor": None}
        raise MetricsUnavailable(path)


def _key():
    return uuid.uuid4().hex * 2


@pytest.fixture(scope="module")
def datos(engines):
    with engines["tabi_admin"].begin() as conn:
        for t in (T, OTRA):
            conn.execute(text("INSERT INTO tabi.tenants (tenant_id, legal_name) VALUES (:t, :n)"),
                         {"t": t, "n": f"Distribuidora sintética {t}"})
            conn.execute(text("""
                INSERT INTO tabi.agent_instances (tenant_id, agent_code, agent_version, data_sources, rule_params,
                                                  human_owner_email, updated_by)
                VALUES (:t, 'COLLECTIONS', '1.0.0', ARRAY['sm360'], '{}', 'cobranzas@demo.invalid', 'prueba')
            """), {"t": t})
        inst = conn.execute(text("SELECT agent_instance_id FROM tabi.agent_instances WHERE tenant_id = :t"),
                            {"t": T}).scalar_one()

        def hallazgo(status, sev, detected, closed=None, prio=1, potencial=1_000_000, estimado=500_000,
                     regla="COB-R1", nombre="Cliente <b>Uno</b>", razon=None):
            return conn.execute(text("""
                INSERT INTO tabi.findings (finding_key, tenant_id, agent_instance_id, rule_id, business_process,
                       entity_type, entity_id, indicator, severity, priority_score, status, resolution_criteria,
                       impact_potential, impact_estimated, currency, impact_method, current_payload,
                       first_detected_at, closed_at, closed_by, close_reason)
                VALUES (:k, :t, :i, :r, 'COLLECTIONS', 'CUSTOMER', 'C1', 'x', :s, :p, :st, '{}', :ip, :ie, 'CLP',
                        'prueba', CAST(:pl AS jsonb), :d, CAST(:c AS timestamptz),
                        CASE WHEN CAST(:c AS timestamptz) IS NULL THEN NULL ELSE 'prueba' END, :cr)
                RETURNING finding_id
            """), {"k": _key(), "t": T, "i": inst, "r": regla, "s": sev, "p": prio, "st": status, "ip": potencial,
                   "ie": estimado, "pl": json.dumps({"customer_name": nombre}), "d": detected, "c": closed,
                   "cr": razon}).scalar_one()

        def accion(f, status, due, title="Llamar al cliente"):
            return conn.execute(text("""
                INSERT INTO tabi.actions (action_key, tenant_id, finding_id, action_template, kind, status,
                       autonomy_level, requires_approval, owner_email, due_date, payload, external_task_id)
                VALUES (:k, :t, :f, 'LLAMADA_SEGUIMIENTO', 'TASK', :s, 2, true, 'ana@demo.invalid', :d,
                        CAST(:p AS jsonb), 'TAR-9')
                RETURNING action_id
            """), {"k": _key(), "t": T, "f": f, "s": status, "d": due,
                   "p": json.dumps({"title": title})}).scalar_one()

        # Abiertos: 2 HIGH (uno nuevo en la semana), 1 CRITICAL viejo, 1 COB-D (alerta de datos).
        f1 = hallazgo("OPEN", "HIGH", DENTRO, prio=50)
        f2 = hallazgo("IN_PROGRESS", "HIGH", FUERA, prio=90)
        f3 = hallazgo("PERSISTENT", "CRITICAL", FUERA, prio=10)
        hallazgo("OPEN", "HIGH", FUERA, regla="COB-D", potencial=None, estimado=None, prio=0)
        # Cerrados: uno resuelto en la semana (en el borde del domingo), uno no verificable en la semana, uno fuera.
        f5 = hallazgo("RESOLVED", "HIGH", FUERA, closed=BORDE)
        hallazgo("NOT_VERIFIABLE", "MEDIUM", FUERA, closed=DENTRO, razon="verificación: NOT_VERIFIABLE (nota de crédito)")
        hallazgo("RESOLVED", "LOW", FUERA, closed=FUERA)

        accion(f1, "PROPOSED", date(2026, 12, 30))
        accion(f2, "OVERDUE", date(2026, 12, 4), "Escalar a gerencia")          # 10 días de atraso al 14-dic
        a3 = accion(f3, "REJECTED", date(2026, 12, 30))
        a5 = accion(f5, "EXECUTED", date(2026, 12, 9))
        conn.execute(text("INSERT INTO tabi.approvals (tenant_id, action_id, decision, decided_by, reason, decided_at) "
                          "VALUES (:t, :a, 'REJECT', 'x@demo.invalid', 'prueba', :d)"), {"t": T, "a": a3, "d": DENTRO})
        conn.execute(text("INSERT INTO tabi.domain_events (tenant_id, event_type, aggregate_id, payload, created_at) "
                          "VALUES (:t, 'tf.status_changed', :a, '{\"action_status\": \"EXECUTED\"}', :d)"),
                     {"t": T, "a": a5, "d": DENTRO})
        # Verificaciones: dos en la semana (una en el borde), una antes; la estimación NUNCA entra al verificado.
        for f, out, imp, cuando in [(f5, "RESOLVED", 800_000, BORDE), (f3, "PERSISTENT", 0, DENTRO),
                                    (f3, "PARTIALLY_RESOLVED", 300_000, FUERA)]:
            conn.execute(text("""
                INSERT INTO tabi.verifications (tenant_id, finding_id, rule_id, scheduled_for, executed_at, outcome,
                                                verified_impact)
                VALUES (:t, :f, 'COB-R1', :d, :e, :o, :i)
            """), {"t": T, "f": f, "d": cuando.date(), "e": cuando, "o": out, "i": imp})
    return True


def _gen(engines, **kw):
    return weekly.generate(engines["tabi_runtime"], T, kw.pop("metrics", MetricsClient(FakeSM360().fetch)),
                           now=kw.pop("now", NOW), **kw)


def _report(engines, report_id, tenant=T):
    with tenant_transaction(engines["tabi_runtime"], tenant) as conn:
        return conn.execute(text("SELECT * FROM tabi.reports WHERE report_id = :r"), {"r": report_id}).mappings().first()


def test_semana_anterior_en_hora_local():
    assert weekly.previous_week(date(2026, 12, 14)) == (START, END)
    assert weekly.previous_week(date(2026, 12, 20)) == (START, END)


def test_cifras_del_informe(engines, datos):
    r = _gen(engines)
    rep = _report(engines, r["report_id"])
    f = rep["figures"]
    assert (rep["period_start"], rep["period_end"], rep["version"]) == (START, END, 1)
    assert f["verified"] == {"period_impact": 800_000, "cumulative_impact": 1_100_000,
                             "by_outcome": {"RESOLVED": 1, "PERSISTENT": 1}}
    assert f["findings"]["open_by_severity"] == {"CRITICAL": 1, "HIGH": 3, "MEDIUM": 0, "LOW": 0}
    assert f["findings"]["new_in_period"] == 1 and f["findings"]["closed_in_period"] == 2
    assert f["findings"]["potential_impact_open"] == 3_000_000 and f["findings"]["estimated_impact_open"] == 1_500_000
    a = f["actions"]
    assert (a["awaiting_decision"], a["in_course"], a["overdue"], a["executed_in_period"], a["rejected_in_period"]) \
        == (1, 0, 1, 1, 1)
    assert a["overdue_list"][0]["days_late"] == 10 and a["overdue_list"][0]["title"] == "Escalar a gerencia"
    assert [x["rule_id"] for x in f["top_priorities"]][:3] == ["COB-R1", "COB-R1", "COB-R1"]
    assert f["top_priorities"][0]["action_status"] == "OVERDUE"
    pf = f["portfolio"]
    assert pf["available"] and pf["overdue_amount"] == 8_000_000 and pf["overdue_change_pct"] == -20.0
    assert pf["over60"] == 2_500_000 and pf["over60_start"] == 3_000_000
    att = f["attention"]
    assert len(att["not_verifiable"]) == 1 and att["data_unreliable"] is True
    assert [x["days_late"] for x in att["overdue_over_7_days"]] == [10]
    # Huella y HTML
    assert rep["figures_sha256"] == hashlib.sha256(weekly.canonical(f).encode()).hexdigest()
    assert rep["data_reliable"] is True and "$800.000" in rep["html"] and "bajó 20.0 %" in rep["html"]
    assert "<b>Uno</b>" not in rep["html"] and "&lt;b&gt;Uno&lt;/b&gt;" in rep["html"]     # contenido escapado


def test_regenerar_crea_version_nueva(engines, datos):
    r = _gen(engines)
    assert r["version"] >= 2
    with tenant_transaction(engines["tabi_runtime"], T) as conn:
        assert conn.execute(text("SELECT count(*) FROM tabi.audit_log WHERE action = 'report.generated' "
                                 "AND actor = 'system:report'")).scalar() == r["version"]


def test_datos_viejos_no_presentan_cartera_como_actual(engines, datos):
    r = _gen(engines, metrics=MetricsClient(FakeSM360(fresh=False).fetch))
    rep = _report(engines, r["report_id"])
    assert rep["data_reliable"] is False and rep["figures"]["portfolio"]["available"] is False
    assert "Sin cifras de cartera confiables" in rep["html"]
    # Sin conexión a SM360 también se genera, marcado igual.
    r = _gen(engines, metrics=None)
    assert _report(engines, r["report_id"])["figures"]["portfolio"]["available"] is False


def test_programacion_semanal(engines, datos):
    with tenant_transaction(engines["tabi_runtime"], OTRA) as conn:
        assert not weekly.is_due(conn, datetime(2026, 12, 14, 10, 59, tzinfo=timezone.utc))   # lunes 07:59 local
        assert weekly.is_due(conn, datetime(2026, 12, 14, 11, 1, tzinfo=timezone.utc))        # lunes 08:01 local
        assert weekly.is_due(conn, datetime(2026, 12, 16, 15, tzinfo=timezone.utc))           # miércoles: se recupera
    weekly.generate(engines["tabi_runtime"], OTRA, None, now=NOW)
    with tenant_transaction(engines["tabi_runtime"], OTRA) as conn:
        assert not weekly.is_due(conn, datetime(2026, 12, 15, 15, tzinfo=timezone.utc))       # ya existe


def test_aislamiento_e_interruptor(engines, datos):
    with tenant_transaction(engines["tabi_runtime"], OTRA) as conn:
        assert conn.execute(text("SELECT count(*) FROM tabi.reports WHERE tenant_id = :t"), {"t": T}).scalar() == 0
        otra = conn.execute(text("SELECT figures FROM tabi.reports ORDER BY generated_at DESC LIMIT 1")).scalar()
    assert otra["findings"]["open_total"] == 0 and otra["verified"]["cumulative_impact"] == 0
    assert weekly.generate(engines["tabi_runtime"], T, None, now=NOW, kill_switch=True)["status"] == "skipped"


def test_runtime_no_puede_alterar_un_informe(engines, datos):
    from sqlalchemy.exc import ProgrammingError
    with pytest.raises(ProgrammingError), tenant_transaction(engines["tabi_runtime"], T) as conn:
        conn.execute(text("UPDATE tabi.reports SET html = 'x'"))


def test_resumen_con_ia_o_plantilla(engines, datos):
    from tabi.ai.provider import Completion
    from tabi.ai.writer import AIConfig, AIWriter

    class Fijo:
        name, model = "fake", "gpt-6-luna"

        def __init__(self, frases):
            self.frases, self.vistos = frases, []

        def complete(self, system, user, schema_name, schema, max_output_tokens):
            self.vistos.append(user)
            return Completion({"resumen": self.frases}, 800, 120, 9)

    bueno = Fijo(["El impacto verificado de la semana fue $800.000.", "Quedan 4 hallazgos abiertos."])
    r = _gen(engines, writer=AIWriter(engines["tabi_runtime"], T, bueno, AIConfig(enabled=True)))
    rep = _report(engines, r["report_id"])
    assert rep["figures"]["narrative"] == {"sentences": bueno.frases, "generated_by": "llm:gpt-6-luna"}
    assert "Resumen redactado con IA" in rep["html"] and "$800.000" in rep["html"]
    assert "Uno" not in bueno.vistos[0] and "ana@demo.invalid" not in bueno.vistos[0]   # sin clientes ni personas
    malo = Fijo(["Se recuperaron $5.000.000 gracias a TABI."])
    r = _gen(engines, writer=AIWriter(engines["tabi_runtime"], T, malo, AIConfig(enabled=True)))
    nar = _report(engines, r["report_id"])["figures"]["narrative"]
    assert nar["generated_by"] == "template" and nar["sentences"][0].startswith("Impacto verificado de la semana")
