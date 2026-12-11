"""Pasarela de IA (Fase 3c, docs/08). Proveedor simulado: ninguna prueba llama a OpenAI."""

import json

import pytest
from sqlalchemy import text

from tabi.ai.guard import Pseudonymizer, allowed_numbers, invented_numbers, unknown_pseudonyms
from tabi.ai.provider import Completion, ProviderError, cost_usd
from tabi.ai.writer import AIConfig, AIWriter
from tabi.db import tenant_transaction

T = "demo-ia"
FACTS = {"regla": "COB-R1", "severidad": "HIGH", "plantilla_accion": "LLAMADA_SEGUIMIENTO",
         "saldo_vencido": "$12.250.000", "documentos_vencidos": 4, "max_dias_atraso": 75, "peor_tramo": "61-90",
         "factor_deterioro": 0.123, "evidencias": ["doc:INVOICE:1276"]}


class FakeProvider:
    name, model = "fake", "gpt-6-luna"

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def complete(self, system, user, schema_name, schema, max_output_tokens):
        self.requests.append({"system": system, "user": user, "schema": schema_name})
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return Completion(r, 1000, 200, 15)


def accion(titulo="Llamar a CLIENTE_01 por $12.250.000 vencidos",
           just="CLIENTE_01 acumula 4 documentos vencidos; el más antiguo con 75 días (tramo 61-90).",
           causa="Posible tensión de caja del cliente."):
    return {"titulo": titulo, "justificacion": just, "confianza": "media",
            "posibles_causas": [{"texto": causa, "tipo": "hipotesis", "evidencia_ref": None}]}


# ------------------------------------------------------------------ controles puros
def test_seudonimos_y_restitucion():
    p = Pseudonymizer()
    assert p.alias("Distribuidora Peumo Ltda.") == "CLIENTE_01" and p.alias("Otra") == "CLIENTE_02"
    assert p.alias("Distribuidora Peumo Ltda.") == "CLIENTE_01"
    assert p.restore("Llamar a CLIENTE_01") == "Llamar a Distribuidora Peumo Ltda."
    assert unknown_pseudonyms("CLIENTE_01 y CLIENTE_07", p.aliases) == {"CLIENTE_07"}


@pytest.mark.parametrize("texto, inventados", [
    ("Saldo de $12.250.000 en 4 documentos", []),
    ("Atraso de 75 días, tramo 61-90", []),
    ("Factor 0,12 de deterioro", []),                 # redondeo al mostrar de 0.123
    ("Factor 0.123", []),
    ("Saldo de 12,3 millones", ["12,3"]),            # abreviar es inventar
    ("Recuperar $9.800.000 (80 %)", ["9.800.000", "80"]),
    ("Revisar el CLIENTE_01 hoy", []),               # los dígitos del seudónimo no cuentan
])
def test_control_de_cifras(texto, inventados):
    assert invented_numbers(texto, allowed_numbers(FACTS)) == inventados


def test_costo_con_precio_oficial():
    assert cost_usd("gpt-6.1-terra", 1_000_000, 0) == 1.0 and cost_usd("gpt-6.1-terra", 0, 1_000_000) == 5.0


# ------------------------------------------------------------------ redactor (con base de datos)
@pytest.fixture(scope="module")
def empresa(engines):
    with engines["tabi_admin"].begin() as conn:
        conn.execute(text("INSERT INTO tabi.tenants (tenant_id, legal_name) VALUES (:t, 'IA demo')"), {"t": T})
        conn.execute(text("""
            INSERT INTO tabi.agent_instances (tenant_id, agent_code, agent_version, data_sources, rule_params,
                                              human_owner_email, updated_by)
            VALUES (:t, 'COLLECTIONS', '1.0.0', ARRAY['sm360'], '{}', 'cobranzas@demo.invalid', 'prueba')
        """), {"t": T})
    return T


def _writer(engines, provider, enabled=True, kill=False):
    return AIWriter(engines["tabi_runtime"], T, provider, AIConfig(enabled=enabled, kill_switch=kill))


def _calls(engines):
    with tenant_transaction(engines["tabi_runtime"], T) as conn:
        return [tuple(r) for r in conn.execute(text(
            "SELECT purpose, outcome, tokens_in, cost_usd > 0, prompt_sha256 IS NOT NULL FROM tabi.llm_calls "
            "ORDER BY created_at, llm_call_id")).all()]


def _reset_calls(engines):
    with engines["tabi_admin"].begin() as conn:
        conn.execute(text("DELETE FROM tabi.llm_calls WHERE tenant_id = :t"), {"t": T})


def test_ningun_dato_personal_llega_al_proveedor(engines, empresa):
    _reset_calls(engines)
    fake = FakeProvider(accion())
    r = _writer(engines, fake).action_text(FACTS, "Distribuidora Peumo Ltda.")
    sent = json.dumps(fake.requests, ensure_ascii=False)
    assert "Peumo" not in sent and "@" not in sent and "CLIENTE_01" in sent
    assert r["title"] == "Llamar a Distribuidora Peumo Ltda. por $12.250.000 vencidos"
    assert r["generated_by"] == "llm:gpt-6-luna" and r["confidence"] == "media"
    assert _calls(engines) == [("action_text", "ok", 1000, True, True)]


def test_cifra_inventada_reintenta_y_luego_acepta(engines, empresa):
    _reset_calls(engines)
    fake = FakeProvider(accion(titulo="Recuperar $9.800.000 de CLIENTE_01"), accion())
    assert _writer(engines, fake).action_text(FACTS, "Cliente X") is not None
    assert [c[1] for c in _calls(engines)] == ["numbers_mismatch", "ok"]


def test_dos_fallas_vuelven_a_la_plantilla(engines, empresa):
    _reset_calls(engines)
    fake = FakeProvider(accion(just="Llamar a CLIENTE_07"), ProviderError("HTTP 500"))
    assert _writer(engines, fake).action_text(FACTS, "Cliente X") is None
    assert [c[1] for c in _calls(engines)] == ["schema_invalid", "error"]


def test_esquema_invalido_y_largo_excesivo(engines, empresa):
    _reset_calls(engines)
    malo = accion()
    malo["confianza"] = "total"
    fake = FakeProvider(malo, accion(just="x" * 2000))
    assert _writer(engines, fake).action_text(FACTS, None) is None
    assert [c[1] for c in _calls(engines)] == ["schema_invalid", "schema_invalid"]


def test_interruptores_no_llaman(engines, empresa):
    _reset_calls(engines)
    fake = FakeProvider()
    assert _writer(engines, fake, enabled=False).action_text(FACTS, None) is None
    assert _writer(engines, fake, kill=True).action_text(FACTS, None) is None
    with engines["tabi_admin"].begin() as conn:
        conn.execute(text("""UPDATE tabi.agent_instances SET rule_params = '{"ai": {"enabled": false}}'
                              WHERE tenant_id = :t"""), {"t": T})
    assert _writer(engines, fake).action_text(FACTS, None) is None
    assert fake.requests == [] and _calls(engines) == []


def test_tope_mensual_usa_plantilla_sin_llamar(engines, empresa):
    _reset_calls(engines)
    with engines["tabi_admin"].begin() as conn:
        conn.execute(text("""UPDATE tabi.agent_instances SET rule_params = '{"ai": {"monthly_budget_usd": 0.0001}}'
                              WHERE tenant_id = :t"""), {"t": T})
    fake = FakeProvider(accion())
    assert _writer(engines, fake).action_text(FACTS, None) is None
    assert fake.requests == [] and [c[1] for c in _calls(engines)] == ["budget_exceeded"]
    with engines["tabi_admin"].begin() as conn:
        conn.execute(text("UPDATE tabi.agent_instances SET rule_params = '{}' WHERE tenant_id = :t"), {"t": T})


def test_resumen_del_informe(engines, empresa):
    fake = FakeProvider({"resumen": ["Impacto verificado de $800.000 en la semana.", "Hay 17 hallazgos abiertos."]})
    facts = {"impacto_verificado_semana": "$800.000", "hallazgos_abiertos": 17}
    assert _writer(engines, fake).report_summary(facts) == ["Impacto verificado de $800.000 en la semana.",
                                                             "Hay 17 hallazgos abiertos."]
    fake = FakeProvider({"resumen": ["Se recuperaron $5.000.000."]}, {"resumen": []})
    assert _writer(engines, fake).report_summary(facts) is None
