"""Agente de Cobranzas (Fase 2c-1): reglas, motor, idempotencia, controles y casos plantados.

Los datos llegan por la Metrics API real de SM360 (TestClient), igual que en producción.
"""

import json
from datetime import date, datetime, timezone

import pytest
from sqlalchemy import text

from sm360core import synthetic
from sm360core.auth import new_credential, sha256_hex
from sm360core.db import tenant_transaction as sm360_tx
from tabi.agents import cobranzas
from tabi.agents.engine import run_collections
from tabi.agents.metrics_client import MetricsClient, MetricsUnavailable
from tabi.agents.schedule import is_due, parse_daily
from tabi.db import tenant_transaction

T = "demo-agente"
AS_OF = date(2026, 12, 8)
NOW = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)


# ------------------------------------------------------------------ reglas puras
def _params(engines):
    with engines["tabi_admin"].connect() as conn:
        rules = conn.execute(text("SELECT rules FROM tabi.agent_definitions "
                                  "WHERE agent_code = 'COLLECTIONS' AND agent_version = '1.0.0'")).scalar_one()
    return cobranzas.merge_params(rules, {})


def test_datos_no_confiables_detienen_las_reglas_de_negocio(engines):
    out = cobranzas.evaluate(_params(engines), {"status": "STALE"}, None, None, None)
    assert [c.rule_id for c in out] == ["COB-D"] and cobranzas.action_for(out[0]) is None


def test_buen_pagador_con_atraso_negativo_no_es_deterioro(engines):
    b = {"items": [{"customer_code": "X", "docs_paid_current_window": 5, "avg_days_late_current_window": -1,
                    "avg_days_late_previous_window": -3, "overdue_amount_now": 0, "overdue_amount_30d_ago": 0}]}
    open_now = {"items": [], "totals": {"by_bucket": {}, "overdue_pct": 0, "overdue_amount": 0}}
    assert cobranzas.evaluate(_params(engines), {"status": "OK"}, open_now, None, b) == []


def test_parametros_por_empresa_se_combinan(engines):
    p = cobranzas.merge_params(_params(engines), {"COB-R1": {"min_amount": 5}})
    assert p["COB-R1"] == {"min_share_of_overdue": 0.01, "min_amount": 5}


@pytest.mark.parametrize("cron, ok", [("0 7 * * *", True), ("30 23 * * *", True), ("0 24 * * *", False),
                                      ("*/5 * * * *", False), ("0 7 * * 1", False)])
def test_programacion_solo_diaria(cron, ok):
    if ok:
        parse_daily(cron)
    else:
        with pytest.raises(ValueError):
            parse_daily(cron)


# ------------------------------------------------------------- integración
@pytest.fixture(scope="module")
def entorno(engines, seed, database):
    from fastapi.testclient import TestClient

    from sm360core import api
    from sm360core.config import get_settings
    mp = pytest.MonkeyPatch()
    for var, rol in [("SM360_INGEST_DATABASE_URL", "sm360_ingest"), ("SM360_READER_DATABASE_URL", "sm360_reader")]:
        mp.setenv(var, database["role_url"](rol).render_as_string(hide_password=False))
    get_settings.cache_clear()
    api._engines.clear()

    with engines["tabi_admin"].begin() as conn:
        conn.execute(text("INSERT INTO tabi.tenants (tenant_id, legal_name) VALUES (:t, 'Demo agente')"), {"t": T})
        conn.execute(text("""
            INSERT INTO tabi.agent_instances (tenant_id, agent_code, agent_version, data_sources, rule_params,
                                              human_owner_email, updated_by)
            VALUES (:t, 'COLLECTIONS', '1.0.0', ARRAY['sm360'], '{}', 'cobranzas@demo.invalid', 'prueba')
        """), {"t": T})
        token_id, token = new_credential("st_")
        conn.execute(text("INSERT INTO sm360.service_tokens (token_id, consumer, tenant_id, secret_sha256) "
                          "VALUES (:i, 'tabi', :t, :h)"), {"i": token_id, "t": T, "h": sha256_hex(token.split(".")[1])})
    with sm360_tx(engines["sm360_ingest"], T) as conn:
        synthetic.load(conn, synthetic.generate(AS_OF))

    client = TestClient(api.app)

    def fetch(path, params):
        r = client.get(path, params=params, headers={"Authorization": f"Bearer {token}"})
        if r.status_code != 200:
            raise MetricsUnavailable(f"{path}: HTTP {r.status_code}")
        return r.json()

    first = run_collections(engines["tabi_runtime"], T, MetricsClient(fetch), now=NOW)
    yield {"fetch": fetch, "first": first}
    for e in api._engines.values():
        e.dispose()
    api._engines.clear()
    get_settings.cache_clear()
    mp.undo()


def _run(engines, entorno, **kw):
    return run_collections(engines["tabi_runtime"], T, MetricsClient(entorno["fetch"]), **{"now": NOW, **kw})


def _findings(engines):
    with tenant_transaction(engines["tabi_runtime"], T) as conn:
        return conn.execute(text("""
            SELECT f.finding_id, f.rule_id, f.entity_id, f.severity, f.status, f.recurrence_of,
                   (SELECT count(*) FROM tabi.actions a WHERE a.finding_id = f.finding_id) AS n_actions
              FROM tabi.findings f
        """)).mappings().all()


def _actions(engines):
    with tenant_transaction(engines["tabi_runtime"], T) as conn:
        return conn.execute(text("""
            SELECT a.*, f.rule_id, f.entity_id FROM tabi.actions a JOIN tabi.findings f USING (finding_id)
        """)).mappings().all()


def test_primera_ejecucion_detecta_los_casos_plantados(engines, entorno):
    r = entorno["first"]
    assert r["status"] == "succeeded" and r["freshness"] == "OK" and r["findings_updated"] == 0
    f = {(x["rule_id"], x["entity_id"]): x for x in _findings(engines)}
    assert f[("COB-R1", "C-PL02")]["severity"] == "CRITICAL"     # deuda > 90 días
    assert ("COB-R2", "C-PL01") in f                            # deterioro de pago
    assert ("COB-R3", "cartera") in f                           # 40 % vencido > 30 %
    for limpio in ("C-PL03", "C-PL05"):                         # pagado / buen pagador
        assert not [k for k in f if k[1] == limpio], limpio
    assert r["findings_new"] == len(f)


def test_acciones_propuestas_con_aprobacion_humana(engines, entorno):
    acciones = _actions(engines)
    assert 0 < len(acciones) <= 10                               # top N por ejecución
    for a in acciones:
        assert a["status"] == "PROPOSED" and a["requires_approval"] and a["autonomy_level"] == 2
        assert a["owner_email"] == "cobranzas@demo.invalid"
        assert a["payload"]["generated_by"] == "template" and a["payload"]["title"]
        if a["action_template"] in ("LLAMADA_SEGUIMIENTO", "PROPONER_CONVENIO"):
            assert a["external_effect"]
    pl02 = next(a for a in acciones if a["entity_id"] == "C-PL02" and a["rule_id"] == "COB-R1")
    assert pl02["action_template"] == "ESCALAR_A_GERENCIA" and pl02["due_date"] == date(2026, 12, 10)
    assert "18.500.000" in pl02["payload"]["description"]


def test_evidencia_y_trazabilidad(engines, entorno):
    run_id = entorno["first"]["run_id"]
    with tenant_transaction(engines["tabi_runtime"], T) as conn:
        ev = conn.execute(text("""
            SELECT e."values" FROM tabi.evidence e JOIN tabi.findings f USING (finding_id)
             WHERE f.entity_id = 'C-PL02' AND f.rule_id = 'COB-R1' AND e.run_id = :r
        """), {"r": run_id}).scalars().all()
        run = conn.execute(text("SELECT * FROM tabi.agent_runs WHERE run_id = :r"), {"r": run_id}).mappings().one()
        eventos = conn.execute(text("SELECT event_type, count(*) FROM tabi.domain_events GROUP BY 1")).all()
    assert sorted(e["days_overdue"] for e in ev)[-1] == 120 and all(e["days_overdue"] > 0 for e in ev)
    assert run["status"] == "succeeded" and run["data_as_of"] is not None
    assert dict(eventos)["finding.created"] == entorno["first"]["findings_new"]
    with engines["tabi_admin"].connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM tabi.audit_log WHERE tenant_id = :t AND correlation_id = :r"),
                            {"t": T, "r": run_id}).scalar() > 0


def test_ejecuciones_repetidas_no_duplican(engines, entorno):
    antes = _findings(engines)
    for _ in range(3):
        r = _run(engines, entorno)
        assert r["status"] == "succeeded" and r["findings_new"] == 0 and r["findings_updated"] == len(antes)
    despues = _findings(engines)
    assert len(despues) == len(antes)
    assert all(x["n_actions"] <= 1 for x in despues)            # una acción por hallazgo y ciclo
    assert len(_actions(engines)) == 10                          # tope de acciones abiertas por responsable
    assert len(despues) > 10                                     # (hay más hallazgos que acciones)
    with tenant_transaction(engines["tabi_runtime"], T) as conn:
        obs = conn.execute(text("SELECT count(*) FROM tabi.finding_observations")).scalar()
    assert obs == 4 * len(antes)


def test_datos_viejos_generan_solo_hallazgo_tecnico(engines, entorno):
    antes = len(_actions(engines))
    r = _run(engines, entorno, now=datetime(2026, 12, 12, tzinfo=timezone.utc))
    assert r["status"] == "succeeded" and r["rules"] == ["COB-D"] and r["actions_proposed"] == 0
    assert len(_actions(engines)) == antes


def test_interruptor_global_y_suspension(engines, entorno):
    assert _run(engines, entorno, kill_switch=True)["status"] == "skipped"
    with engines["tabi_admin"].begin() as conn:
        conn.execute(text("UPDATE tabi.agent_instances SET status = 'suspended', suspended_reason = 'prueba' "
                          "WHERE tenant_id = :t"), {"t": T})
    try:
        r = _run(engines, entorno)
        assert r["status"] == "skipped" and "suspended" in r["skip_reason"]
    finally:
        with engines["tabi_admin"].begin() as conn:
            conn.execute(text("UPDATE tabi.agent_instances SET status = 'active', suspended_reason = NULL "
                              "WHERE tenant_id = :t"), {"t": T})


def test_una_sola_ejecucion_a_la_vez(engines, entorno):
    with engines["tabi_admin"].begin() as conn:
        run_id = conn.execute(text("""
            INSERT INTO tabi.agent_runs (tenant_id, agent_instance_id, agent_version, trigger, status)
            SELECT tenant_id, agent_instance_id, agent_version, 'manual', 'running'
              FROM tabi.agent_instances WHERE tenant_id = :t RETURNING run_id
        """), {"t": T}).scalar_one()
    try:
        r = _run(engines, entorno)
        assert r["status"] == "skipped" and "activa" in r["skip_reason"]
    finally:
        with engines["tabi_admin"].begin() as conn:
            conn.execute(text("UPDATE tabi.agent_runs SET status = 'failed', error = 'prueba' WHERE run_id = :r"),
                         {"r": run_id})


def test_falla_de_metricas_queda_registrada_sin_tocar_hallazgos(engines, entorno):
    antes = _findings(engines)

    def caida(path, params):
        raise MetricsUnavailable(f"{path}: URLError")
    r = run_collections(engines["tabi_runtime"], T, MetricsClient(caida), now=NOW)
    assert r["status"] == "failed" and "URLError" in r["error"]
    assert _findings(engines) == antes


def test_hallazgo_recurrente_sube_un_nivel(engines, entorno):
    with engines["tabi_admin"].begin() as conn:
        conn.execute(text("""
            UPDATE tabi.findings SET status = 'DISMISSED', close_reason = 'prueba de recurrencia',
                   closed_at = :now, closed_by = 'prueba'
             WHERE tenant_id = :t AND rule_id = 'COB-R2' AND entity_id = 'C-PL01'
        """), {"t": T, "now": NOW})
    r = _run(engines, entorno)
    assert r["findings_new"] == 1
    nuevo = [x for x in _findings(engines) if x["rule_id"] == "COB-R2" and x["entity_id"] == "C-PL01"
             and x["status"] == "OPEN"]
    assert len(nuevo) == 1 and nuevo[0]["recurrence_of"] is not None and nuevo[0]["severity"] == "HIGH"


def test_programacion_diaria_en_hora_local(engines, entorno):
    with tenant_transaction(engines["tabi_runtime"], T) as conn:
        # 0 7 * * * en America/Santiago (UTC-3 en diciembre) = 10:00 UTC
        assert not is_due(conn, "COLLECTIONS", datetime(2026, 12, 9, 9, 59, tzinfo=timezone.utc))
        assert is_due(conn, "COLLECTIONS", datetime(2026, 12, 9, 10, 1, tzinfo=timezone.utc))
    r = _run(engines, entorno, trigger="schedule")
    assert r["status"] == "succeeded"
    with tenant_transaction(engines["tabi_runtime"], T) as conn:
        assert not is_due(conn, "COLLECTIONS", datetime.now(timezone.utc))  # ya corrió hoy


def test_runtime_no_puede_cambiar_sus_reglas(engines, entorno):
    from sqlalchemy.exc import ProgrammingError
    with pytest.raises(ProgrammingError), tenant_transaction(engines["tabi_runtime"], T) as conn:
        conn.execute(text("UPDATE tabi.agent_instances SET rule_params = '{\"COB-R1\": {\"min_amount\": 0}}'"))


def test_motor_toma_la_ejecucion_encolada(engines, entorno):
    with engines["tabi_admin"].begin() as conn:
        run_id = conn.execute(text("""
            INSERT INTO tabi.agent_runs (tenant_id, agent_instance_id, agent_version, trigger, status)
            SELECT tenant_id, agent_instance_id, agent_version, 'manual', 'queued'
              FROM tabi.agent_instances WHERE tenant_id = :t RETURNING run_id
        """), {"t": T}).scalar_one()
    r = _run(engines, entorno)
    assert r["status"] == "succeeded" and r["run_id"] == str(run_id)


def test_verificacion_persistente_abre_un_segundo_ciclo_de_accion(engines, entorno):
    """docs/06 §4: tras PERSISTENT el agente propone UNA acción nueva (ciclo 2), sin duplicar."""
    from tabi.agents.engine import action_key
    with engines["tabi_admin"].begin() as conn:
        # Libera el cupo de acciones abiertas del responsable para aislar la regla del ciclo.
        conn.execute(text("UPDATE tabi.actions SET status = 'EXECUTED' WHERE tenant_id = :t"), {"t": T})
        f = conn.execute(text("""
            SELECT f.finding_id, a.action_template FROM tabi.findings f JOIN tabi.actions a USING (finding_id)
             WHERE f.tenant_id = :t AND f.rule_id = 'COB-R1' ORDER BY f.priority_score DESC LIMIT 1
        """), {"t": T}).mappings().one()
        conn.execute(text("UPDATE tabi.findings SET status = 'PERSISTENT' WHERE finding_id = :f"),
                     {"f": f["finding_id"]})
        conn.execute(text("""
            INSERT INTO tabi.verifications (tenant_id, finding_id, rule_id, scheduled_for, executed_at, outcome)
            VALUES (:t, :f, 'COB-R1', :d, :now, 'PERSISTENT')
        """), {"t": T, "f": f["finding_id"], "d": AS_OF, "now": NOW})
    for _ in range(2):
        _run(engines, entorno)
        acciones = [a for a in _actions(engines) if a["finding_id"] == f["finding_id"]]
        assert len(acciones) == 2
    keys = {a["action_key"] for a in acciones}
    assert action_key(str(f["finding_id"]), f["action_template"], 2) in keys


def test_accion_nueva_se_redacta_con_ia_y_conserva_la_plantilla(engines, entorno):
    """docs/08: la acción se crea con plantilla y, fuera de la transacción, la IA reescribe el texto."""
    from tabi.ai.provider import Completion
    from tabi.ai.writer import AIConfig, AIWriter

    class Eco:
        """Proveedor simulado que redacta solo con cifras de los hechos recibidos."""
        name, model = "fake", "gpt-6-luna"

        def complete(self, system, user, schema_name, schema, max_output_tokens):
            facts = json.loads(user.split("<hechos>\n")[1].split("\n</hechos>")[0])
            return Completion({"titulo": f"Gestionar {facts.get('cliente', 'cartera')}: {facts['saldo_vencido']}",
                               "justificacion": f"Hay {facts['documentos_vencidos']} documentos vencidos.",
                               "posibles_causas": [{"texto": "Posible disputa comercial.", "tipo": "hipotesis",
                                                    "evidencia_ref": None}], "confianza": "media"}, 900, 150, 10)

    with engines["tabi_admin"].begin() as conn:
        f = conn.execute(text("""
            SELECT finding_id, entity_id FROM tabi.findings WHERE tenant_id = :t AND rule_id = 'COB-R1'
               AND status = 'OPEN' ORDER BY priority_score DESC LIMIT 1
        """), {"t": T}).mappings().one()
        conn.execute(text("UPDATE tabi.findings SET status = 'DISMISSED', close_reason = 'prueba IA', closed_at = :n, "
                          "closed_by = 'prueba' WHERE finding_id = :f"), {"f": f["finding_id"], "n": NOW})
    writer = AIWriter(engines["tabi_runtime"], T, Eco(), AIConfig(enabled=True))
    r = _run(engines, entorno, writer=writer)
    assert r["actions_written_by_ai"] >= 1
    nueva = [a for a in _actions(engines) if a["entity_id"] == f["entity_id"] and a["finding_id"] != f["finding_id"]]
    assert len(nueva) == 1
    p = nueva[0]["payload"]
    assert p["generated_by"] == "llm:gpt-6-luna" and nueva[0]["version"] == 2
    assert p["title"].startswith("Gestionar ") and "CLIENTE_" not in p["title"]
    assert p["template_text"]["title"].startswith("Cobranza ") and "redactado con IA" in p["description"]
