"""Motor de verificación (Fase 3a, docs/06-motor-verificacion.md, ADR-011)."""

import json
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from tabi.agents.metrics_client import MetricsClient, MetricsUnavailable
from tabi.agents.verifier import run_verifications, verify_d, verify_r1, verify_r2, verify_r3
from tabi.db import tenant_transaction

T = "demo-verifica"
OTRA = "demo-verifica-b"
NOW = datetime(2026, 12, 24, 12, tzinfo=timezone.utc)          # 09:00 en Santiago
CRIT = {"documents": [{"doc_type": "INVOICE", "doc_entry": e} for e in (101, 102, 103)],
        "baseline_overdue": 1000.0, "resolved_if_reduction_pct_gte": 80, "partial_if_reduction_pct_gte": 30}
BASE = {101: 500.0, 102: 300.0, 103: 200.0}


def st(entry, open_amount, reason=None, found=True):
    return {"doc_entry": entry, "found": found, "open_amount": open_amount, "closed_reason": reason}


# ------------------------------------------------------------------ reglas puras
def test_r1_pagado_completo_resuelve_con_impacto():
    o = verify_r1(CRIT, BASE, [st(101, 0, "PAID"), st(102, 0, "PAID"), st(103, 200)])
    assert o.outcome == "RESOLVED" and o.verified_impact == 800 and o.detail["reduction_pct"] == 80


def test_r1_abono_parcial_cuenta_y_da_parcial():
    o = verify_r1(CRIT, BASE, [st(101, 100), st(102, 300), st(103, 200)])
    assert o.outcome == "PARTIALLY_RESOLVED" and o.verified_impact == 400 and o.observed == 600


def test_r1_sin_cambios_persiste():
    o = verify_r1(CRIT, BASE, [st(101, 500), st(102, 300), st(103, 200)])
    assert o.outcome == "PERSISTENT" and o.verified_impact == 0


def test_r1_anulacion_no_es_cobro_y_sale_de_la_base():
    o = verify_r1(CRIT, BASE, [st(101, 0, "CANCELLED"), st(102, 0, "PAID"), st(103, 0, "PAID")])
    # 500 dólares anulados no se cobraron: base efectiva 500, cobrado 500 -> resuelto, impacto 500 (no 1000)
    assert o.outcome == "RESOLVED" and o.verified_impact == 500 and o.detail["effective_baseline"] == 500


def test_r1_todo_anulado_no_es_verificable():
    o = verify_r1(CRIT, BASE, [st(e, 0, "CANCELLED") for e in BASE])
    assert o.outcome == "NOT_VERIFIABLE" and o.verified_impact is None


def test_r1_nota_de_credito_decisiva_no_es_verificable():
    o = verify_r1(CRIT, BASE, [st(101, 0, "UNKNOWN"), st(102, 0, "PAID"), st(103, 200)])
    assert o.outcome == "NOT_VERIFIABLE" and "nota de crédito" in o.detail["reason"]
    assert o.verified_impact == 300                    # lo confirmado, nunca lo dudoso


def test_r1_nota_de_credito_no_decisiva_no_cuenta():
    o = verify_r1(CRIT, BASE, [st(101, 0, "PAID"), st(102, 0, "PAID"), st(103, 0, "UNKNOWN")])
    assert o.outcome == "RESOLVED" and o.verified_impact == 800


def test_r1_documento_no_encontrado():
    o = verify_r1(CRIT, BASE, [st(101, 0, "PAID"), st(102, 0, found=False), st(103, 200)])
    assert o.outcome == "NOT_VERIFIABLE" and o.detail["missing"] == [102]


@pytest.mark.parametrize("cur, paid, esperado", [(5, 4, "RESOLVED"), (14, 4, "PARTIALLY_RESOLVED"),
                                                 (20, 4, "PERSISTENT"), (5, 1, "NOT_VERIFIABLE")])
def test_r2_deterioro(cur, paid, esperado):
    crit = {"baseline_avg_days_late": 25, "target_avg_days_late": 5, "window_days": 90}
    b = {"avg_days_late_current_window": cur, "docs_paid_current_window": paid}
    assert verify_r2(crit, b, 3).outcome == esperado


@pytest.mark.parametrize("pct, b61, bmas90, esperado", [(10, 50, 50, "RESOLVED"), (10, 150, 0, "PARTIALLY_RESOLVED"),
                                                        (30, 50, 0, "PARTIALLY_RESOLVED"), (30, 200, 0, "PERSISTENT")])
def test_r3_cartera(pct, b61, bmas90, esperado):
    crit = {"max_overdue_pct": 20, "baseline_over60": 100}
    tot = {"overdue_pct": pct, "by_bucket": {"61-90": b61, ">90": bmas90}}
    o = verify_r3(crit, tot)
    assert o.outcome == esperado and o.verified_impact is None


def test_d_frescura():
    assert verify_d("OK").outcome == "RESOLVED" and verify_d("STALE").outcome == "PERSISTENT"


# ------------------------------------------------------------------ integración
class FakeSM360:
    """Metrics API simulada: el contrato real se prueba en test_cobranzas/test_sm360core."""

    def __init__(self):
        self.fresh = True
        self.status = {e: st(e, a) for e, a in BASE.items()}
        self.calls = []

    def fetch(self, path, params):
        self.calls.append(path)
        if path == "/v1/collections/freshness":
            last = NOW - timedelta(hours=2 if self.fresh else 72)
            return {"status": "OK", "last_sync_at": last.isoformat(), "last_snapshot_date": last.date().isoformat()}
        if path == "/v1/collections/documents/status":
            ids = [int(x) for x in params["doc_entries"].split(",")]
            return {"data_as_of": NOW.isoformat(), "items": [self.status[i] for i in ids]}
        raise MetricsUnavailable(path)


@pytest.fixture(scope="module")
def base(engines):
    with engines["tabi_admin"].begin() as conn:
        for t in (T, OTRA):
            conn.execute(text("INSERT INTO tabi.tenants (tenant_id, legal_name) VALUES (:t, 'Verificación')"), {"t": t})
            conn.execute(text("""
                INSERT INTO tabi.agent_instances (tenant_id, agent_code, agent_version, data_sources, rule_params,
                                                  human_owner_email, updated_by)
                VALUES (:t, 'COLLECTIONS', '1.0.0', ARRAY['sm360'], '{}', 'cobranzas@demo.invalid', 'prueba')
            """), {"t": t})
    return True


def nuevo_hallazgo(engines, executed_at: datetime, tenant=T) -> str:
    """Hallazgo COB-R1 cuya acción quedó EXECUTED en `executed_at` (como lo deja la API de ThinksFlow)."""
    with engines["tabi_admin"].begin() as conn:
        inst = conn.execute(text("SELECT agent_instance_id FROM tabi.agent_instances WHERE tenant_id = :t"),
                            {"t": tenant}).scalar_one()
        run = conn.execute(text("""
            INSERT INTO tabi.agent_runs (tenant_id, agent_instance_id, agent_version, trigger, status)
            VALUES (:t, :i, '1.0.0', 'manual', 'succeeded') RETURNING run_id
        """), {"t": tenant, "i": inst}).scalar_one()
        f = conn.execute(text("""
            INSERT INTO tabi.findings (finding_key, tenant_id, agent_instance_id, rule_id, business_process,
                   entity_type, entity_id, indicator, severity, status, resolution_criteria, currency,
                   impact_method, current_payload)
            VALUES (:k, :t, :i, 'COB-R1', 'COLLECTIONS', 'CUSTOMER', 'C-V', 'saldo_vencido_cliente', 'HIGH',
                    'PENDING_VERIFICATION', CAST(:c AS jsonb), 'CLP', 'prueba', '{}')
            RETURNING finding_id
        """), {"k": uuid.uuid4().hex * 2, "t": tenant, "i": inst, "c": json.dumps(CRIT)}).scalar_one()
        for e, amount in BASE.items():
            conn.execute(text("""
                INSERT INTO tabi.evidence (evidence_id, tenant_id, finding_id, run_id, source, reference, as_of,
                                           "values", payload_sha256)
                VALUES (:id, :t, :f, :r, 'sm360.open_items', 'prueba', :d, CAST(:v AS jsonb), :h)
            """), {"id": f"doc:INVOICE:{e}", "t": tenant, "f": f, "r": run, "d": executed_at - timedelta(days=5),
                   "v": json.dumps({"doc_entry": e, "open_amount": amount}), "h": "0" * 64})
        a = conn.execute(text("""
            INSERT INTO tabi.actions (action_key, tenant_id, finding_id, action_template, kind, status,
                   autonomy_level, requires_approval, owner_email, due_date, payload)
            VALUES (:k, :t, :f, 'ESCALAR_A_GERENCIA', 'TASK', 'EXECUTED', 2, true, 'x@demo.invalid', :d, '{}')
            RETURNING action_id
        """), {"k": uuid.uuid4().hex * 2, "t": tenant, "f": f, "d": executed_at.date()}).scalar_one()
        conn.execute(text("""
            INSERT INTO tabi.domain_events (tenant_id, event_type, aggregate_id, payload, created_at)
            VALUES (:t, 'tf.status_changed', :a, '{"action_status": "EXECUTED"}', :c)
        """), {"t": tenant, "a": a, "c": executed_at})
    return str(f)


def _estado(engines, f, tenant=T):
    with tenant_transaction(engines["tabi_runtime"], tenant) as conn:
        fin = conn.execute(text("SELECT status, impact_verified, closed_by FROM tabi.findings WHERE finding_id = :f"),
                           {"f": f}).mappings().first()
        ver = conn.execute(text("SELECT scheduled_for, executed_at, outcome, attempts, verified_impact "
                                "FROM tabi.verifications WHERE finding_id = :f ORDER BY created_at"),
                           {"f": f}).mappings().all()
    return fin, ver


def _limpiar_pendientes(engines):
    """Cada prueba deja sus hallazgos resueltos o los retira para no afectar a las siguientes."""
    with engines["tabi_admin"].begin() as conn:
        conn.execute(text("""
            UPDATE tabi.findings SET status = 'DISMISSED', close_reason = 'fin de prueba', closed_at = now(),
                   closed_by = 'prueba' WHERE tenant_id = :t AND status = 'PENDING_VERIFICATION'
        """), {"t": T})


def test_programa_una_vez_y_no_ejecuta_antes_de_tiempo(engines, base):
    f = nuevo_hallazgo(engines, NOW - timedelta(days=3))
    sm = FakeSM360()
    for _ in range(2):
        r = run_verifications(engines["tabi_runtime"], T, MetricsClient(sm.fetch), now=NOW)
        assert r["due"] == 0 and r["verified"] == 0
    fin, ver = _estado(engines, f)
    assert fin["status"] == "PENDING_VERIFICATION" and len(ver) == 1
    assert ver[0]["scheduled_for"] == (NOW - timedelta(days=3)).date() + timedelta(days=14)
    assert sm.calls == []                               # sin verificaciones vencidas no consulta SM360
    _limpiar_pendientes(engines)


def test_resuelto_cierra_con_impacto_y_trazabilidad(engines, base):
    f = nuevo_hallazgo(engines, NOW - timedelta(days=15))
    sm = FakeSM360()
    sm.status.update({101: st(101, 0, "PAID"), 102: st(102, 0, "PAID")})
    r = run_verifications(engines["tabi_runtime"], T, MetricsClient(sm.fetch), now=NOW)
    assert r["verified"] == 1 and r["outcomes"] == {"RESOLVED": 1}
    fin, ver = _estado(engines, f)
    assert fin["status"] == "RESOLVED" and float(fin["impact_verified"]) == 800 and fin["closed_by"] == "system:verifier"
    assert ver[0]["outcome"] == "RESOLVED" and ver[0]["executed_at"] is not None
    with tenant_transaction(engines["tabi_runtime"], T) as conn:
        assert conn.execute(text("SELECT count(*) FROM tabi.domain_events WHERE aggregate_id = :f "
                                 "AND event_type = 'finding.verified'"), {"f": f}).scalar() == 1
        assert conn.execute(text("SELECT count(*) FROM tabi.audit_log WHERE object_id = :f "
                                 "AND action = 'finding.verified' AND actor = 'system:verifier'"), {"f": f}).scalar() == 1
    # Repetir no duplica nada.
    r = run_verifications(engines["tabi_runtime"], T, MetricsClient(sm.fetch), now=NOW)
    assert r["verified"] == 0 and len(_estado(engines, f)[1]) == 1


def test_datos_viejos_posterga_y_al_septimo_dia_no_es_verificable(engines, base):
    f = nuevo_hallazgo(engines, NOW - timedelta(days=15))
    sm = FakeSM360()
    sm.fresh = False
    for dia in range(6):
        hoy = NOW + timedelta(days=dia)
        r = run_verifications(engines["tabi_runtime"], T, MetricsClient(sm.fetch), now=hoy)
        assert r["postponed"] == 1
        # Mismo día: no se reintenta.
        assert run_verifications(engines["tabi_runtime"], T, MetricsClient(sm.fetch), now=hoy)["due"] == 0
    assert _estado(engines, f)[0]["status"] == "PENDING_VERIFICATION"
    r = run_verifications(engines["tabi_runtime"], T, MetricsClient(sm.fetch), now=NOW + timedelta(days=6))
    fin, ver = _estado(engines, f)
    assert r["outcomes"] == {"NOT_VERIFIABLE": 1} and fin["status"] == "NOT_VERIFIABLE" and ver[0]["attempts"] == 7


def test_persistente_deja_el_hallazgo_abierto(engines, base):
    f = nuevo_hallazgo(engines, NOW - timedelta(days=15))
    run_verifications(engines["tabi_runtime"], T, MetricsClient(FakeSM360().fetch), now=NOW)
    fin, ver = _estado(engines, f)
    assert fin["status"] == "PERSISTENT" and fin["closed_by"] is None and ver[0]["verified_impact"] == 0


def test_interruptor_global_no_toca_nada(engines, base):
    f = nuevo_hallazgo(engines, NOW - timedelta(days=15))
    r = run_verifications(engines["tabi_runtime"], T, MetricsClient(FakeSM360().fetch), now=NOW, kill_switch=True)
    assert r["status"] == "skipped"
    fin, ver = _estado(engines, f)
    assert fin["status"] == "PENDING_VERIFICATION" and ver == []
    _limpiar_pendientes(engines)


def test_una_empresa_no_verifica_ni_ve_hallazgos_de_otra(engines, base):
    f = nuevo_hallazgo(engines, NOW - timedelta(days=15), tenant=OTRA)
    run_verifications(engines["tabi_runtime"], T, MetricsClient(FakeSM360().fetch), now=NOW)
    fin, ver = _estado(engines, f, tenant=OTRA)
    assert fin["status"] == "PENDING_VERIFICATION" and ver == []
    assert _estado(engines, f, tenant=T)[0] is None     # RLS: invisible desde la otra empresa
