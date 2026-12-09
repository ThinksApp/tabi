"""Pruebas de SM360 Core: reglas, generador sintético, fotos, métricas, credenciales y API."""

import re
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

import pytest
from sqlalchemy import text

from sm360core import metrics, snapshot, synthetic
from sm360core.auth import AuthError, new_credential, sha256_hex, verify_ingest_key, verify_service_token
from sm360core.db import tenant_transaction
from sm360core.rules import bucket_for

ROOT = Path(__file__).resolve().parent.parent
AS_OF = date(2026, 12, 8)
DEMO = "demo-sm360"
DEMO_OTRO = "demo-otro"


# ------------------------------------------------------------ sin base de datos
@pytest.mark.parametrize("dias, tramo", [(-10, "AL_DIA"), (0, "AL_DIA"), (1, "1-30"), (30, "1-30"),
                                         (31, "31-60"), (60, "31-60"), (61, "61-90"), (90, "61-90"),
                                         (91, ">90"), (400, ">90")])
def test_tramos_de_antiguedad(dias, tramo):
    assert bucket_for(dias) == tramo


def test_generador_es_deterministico():
    a = synthetic.generate(AS_OF, seed=7)
    b = synthetic.generate(AS_OF, seed=7)
    assert a.customers == b.customers and a.documents == b.documents and a.snapshots == b.snapshots
    assert synthetic.generate(AS_OF, seed=8).documents != a.documents


def test_generador_sin_datos_identificables():
    data = synthetic.generate(AS_OF)
    assert all(c["tax_id"] is None for c in data.customers)
    assert {c["customer_code"] for c in data.customers} >= set(synthetic.PLANTED)


def test_paquetes_independientes():
    """ADR-010: sm360core y tabi no se importan entre sí."""
    patron = {"sm360core": re.compile(r"^\s*(from|import)\s+tabi\b", re.M),
              "tabi": re.compile(r"^\s*(from|import)\s+sm360core\b", re.M)}
    for paquete, regex in patron.items():
        for archivo in (ROOT / "src" / paquete).rglob("*.py"):
            assert not regex.search(archivo.read_text(encoding="utf-8")), archivo


# ------------------------------------------------------------- con base de datos
@pytest.fixture(scope="module")
def demo(engines, seed):
    with engines["tabi_admin"].begin() as conn:
        for t in (DEMO, DEMO_OTRO):
            conn.execute(text("INSERT INTO tabi.tenants (tenant_id, legal_name) VALUES (:t, 'Demo sintética') "
                              "ON CONFLICT DO NOTHING"), {"t": t})
    data = synthetic.generate(AS_OF)
    with tenant_transaction(engines["sm360_ingest"], DEMO) as conn:
        synthetic.load(conn, data)
    with tenant_transaction(engines["sm360_ingest"], DEMO) as conn:  # recargar no duplica
        synthetic.load(conn, data)
    return data


def _open_on(data, day):
    return [s for s in data.snapshots if s["snapshot_date"] == day]


def test_carga_idempotente(engines, demo):
    with tenant_transaction(engines["sm360_reader"], DEMO) as conn:
        assert conn.execute(text("SELECT count(*) FROM sm360.ar_snapshots")).scalar() == len(demo.snapshots)
        assert conn.execute(text("SELECT count(*) FROM sm360.ar_documents")).scalar() == len(demo.documents)


def test_foto_calculada_coincide_con_la_simulada(engines, demo):
    """La foto que SM360 toma desde ar_documents es igual a la simulada día a día."""
    esperado = {(s["doc_entry"], float(s["open_amount"]), s["days_overdue"], s["bucket"])
                for s in _open_on(demo, AS_OF)}
    with tenant_transaction(engines["sm360_ingest"], DEMO) as conn:
        assert snapshot.take_snapshot(conn, AS_OF) == len(esperado)
        assert snapshot.take_snapshot(conn, AS_OF) == len(esperado)  # rehacer la foto no duplica
        obtenido = {(r.doc_entry, float(r.open_amount), r.days_overdue, r.bucket) for r in conn.execute(text(
            "SELECT doc_entry, open_amount, days_overdue, bucket FROM sm360.ar_snapshots WHERE snapshot_date = :d"),
            {"d": AS_OF})}
    assert obtenido == esperado


def test_open_items_cuadra_con_los_datos(engines, demo):
    filas = _open_on(demo, AS_OF)
    total = sum(s["open_amount"] for s in filas)
    vencido = sum(s["open_amount"] for s in filas if s["days_overdue"] > 0)
    tramos = defaultdict(float)
    for s in filas:
        tramos[s["bucket"]] += s["open_amount"]
    with tenant_transaction(engines["sm360_reader"], DEMO) as conn:
        r = metrics.open_items(conn, AS_OF, limit=10_000)
    assert r["totals"]["open_amount"] == pytest.approx(total)
    assert r["totals"]["overdue_amount"] == pytest.approx(vencido)
    assert sum(r["totals"]["by_bucket"].values()) == pytest.approx(total)
    for tramo, monto in tramos.items():
        assert r["totals"]["by_bucket"][tramo] == pytest.approx(monto)
    assert len(r["items"]) == len(filas) and r["next_cursor"] is None
    assert r["currency"] == "CLP"


def test_open_items_pagina_y_filtra(engines, demo):
    with tenant_transaction(engines["sm360_reader"], DEMO) as conn:
        p1 = metrics.open_items(conn, AS_OF, overdue_only=True, limit=5)
        p2 = metrics.open_items(conn, AS_OF, overdue_only=True, limit=5, offset=5)
        pl02 = metrics.open_items(conn, AS_OF, customer_code="C-PL02")
    assert p1["next_cursor"] == "5" and all(i["days_overdue"] > 0 for i in p1["items"] + p2["items"])
    assert not {i["doc_entry"] for i in p1["items"]} & {i["doc_entry"] for i in p2["items"]}
    assert p1["items"][0]["days_overdue"] >= p1["items"][-1]["days_overdue"]
    critica = [i for i in pl02["items"] if i["bucket"] == ">90"]
    assert len(critica) == 1 and critica[0]["days_overdue"] == 120 and critica[0]["open_amount"] == 18_500_000


def test_comportamiento_detecta_deterioro_y_control(engines, demo):
    with tenant_transaction(engines["sm360_reader"], DEMO) as conn:
        r = {i["customer_code"]: i for i in metrics.payment_behavior(conn, AS_OF, 90)["items"]}
    assert r["C-PL01"]["avg_days_late_previous_window"] <= 1
    assert r["C-PL01"]["avg_days_late_current_window"] == pytest.approx(35, abs=1)
    assert r["C-PL05"]["avg_days_late_current_window"] <= 0
    assert r["C-PL05"]["overdue_amount_now"] == 0


def test_comportamiento_coincide_con_fechas_de_pago_reales(engines, demo):
    """La fecha de pago inferida de las fotos es la fecha real del generador."""
    desde = AS_OF - timedelta(days=90)
    por_cliente = defaultdict(list)
    for doc in demo.documents:
        pagado = demo.paid_dates.get(doc["doc_entry"])
        if pagado and desde < pagado <= AS_OF and pagado > doc["doc_date"] and pagado > demo.start:
            por_cliente[doc["customer_code"]].append((pagado - doc["due_date"]).days)
    with tenant_transaction(engines["sm360_reader"], DEMO) as conn:
        r = {i["customer_code"]: i for i in metrics.payment_behavior(conn, AS_OF, 90)["items"]}
    for cliente, atrasos in por_cliente.items():
        assert r[cliente]["docs_paid_current_window"] == len(atrasos), cliente
        assert r[cliente]["avg_days_late_current_window"] == pytest.approx(sum(atrasos) / len(atrasos), abs=0.051)  # redondeo a 1 decimal


def test_estado_de_documentos_para_verificacion(engines, demo):
    pl03 = next(d for d in demo.documents if d["customer_code"] == "C-PL03")
    pl02 = next(d for d in demo.documents if d["customer_code"] == "C-PL02")
    with tenant_transaction(engines["sm360_reader"], DEMO) as conn:
        antes = metrics.documents_status(conn, [pl03["doc_entry"]], AS_OF - timedelta(days=3))["items"][0]
        r = {i["doc_entry"]: i for i in metrics.documents_status(
            conn, [pl03["doc_entry"], pl02["doc_entry"], 999_999], AS_OF)["items"]}
    assert antes["open_amount"] == 3_400_000 and antes["closed_reason"] is None
    assert r[pl03["doc_entry"]] == {"doc_entry": pl03["doc_entry"], "found": True, "open_amount": 0.0,
                                    "closed_reason": "PAID"}
    assert r[pl02["doc_entry"]]["open_amount"] == 18_500_000
    assert r[999_999]["found"] is False


def test_sobre_limite_de_credito(engines, demo):
    with tenant_transaction(engines["sm360_reader"], DEMO) as conn:
        r = conn.execute(text("""
            SELECT c.credit_limit, sum(s.open_amount) AS abierto FROM sm360.ar_snapshots s
              JOIN sm360.customers c USING (tenant_id, customer_code)
             WHERE s.snapshot_date = :d AND s.customer_code = 'C-PL04' GROUP BY c.credit_limit
        """), {"d": AS_OF}).one()
    assert r.abierto > r.credit_limit


def test_frescura(engines, demo):
    from datetime import datetime, timezone
    with tenant_transaction(engines["sm360_reader"], DEMO) as conn:
        ok = metrics.freshness(conn, now=datetime(2026, 12, 8, 12, tzinfo=timezone.utc))
        viejo = metrics.freshness(conn, now=datetime(2026, 12, 12, tzinfo=timezone.utc))
    assert ok["status"] == "OK" and ok["tenant_id"] == DEMO and ok["last_snapshot_date"] == "2026-12-08"
    assert viejo["status"] == "STALE"


def test_metricas_aisladas_por_empresa(engines, demo):
    with tenant_transaction(engines["sm360_reader"], DEMO_OTRO) as conn:
        r = metrics.open_items(conn, AS_OF)
        assert r["items"] == [] and r["totals"]["open_amount"] == 0
        assert metrics.payment_behavior(conn, AS_OF)["items"] == []
        assert metrics.freshness(conn)["status"] == "STALE"


# ------------------------------------------------------------------ credenciales
@pytest.fixture(scope="module")
def credenciales(engines, demo):
    creds = {}
    with engines["tabi_admin"].begin() as conn:
        for nombre, tabla, prefijo, extra in [
            ("ingesta", "ingest_keys", "ik_", "description"),
            ("token", "service_tokens", "st_", "consumer"),
            ("token_otro", "service_tokens", "st_", "consumer"),
            ("revocado", "service_tokens", "st_", "consumer"),
        ]:
            cred_id, cred = new_credential(prefijo)
            id_col = "key_id" if tabla == "ingest_keys" else "token_id"
            tenant = DEMO_OTRO if nombre == "token_otro" else DEMO
            conn.execute(text(f"INSERT INTO sm360.{tabla} ({id_col}, tenant_id, secret_sha256, {extra}, status) "
                              "VALUES (:i, :t, :h, 'prueba', :s)"),
                         {"i": cred_id, "t": tenant, "h": sha256_hex(cred.split('.')[1]),
                          "s": "revoked" if nombre == "revocado" else "active"})
            creds[nombre] = cred
    return creds


def test_credenciales_se_verifican(engines, credenciales):
    with engines["sm360_ingest"].begin() as conn:
        assert verify_ingest_key(conn, credenciales["ingesta"]) == DEMO
    with engines["sm360_reader"].begin() as conn:
        assert verify_service_token(conn, credenciales["token"]) == ("prueba", DEMO)
    malas = [None, "", "sin-punto", credenciales["token"] + "x", credenciales["revocado"],
             credenciales["token"].split(".")[0] + ".otro-secreto"]
    for mala in malas:
        with engines["sm360_reader"].begin() as conn, pytest.raises(AuthError):
            verify_service_token(conn, mala)


def test_roles_no_leen_credenciales_ajenas(engines):
    from sqlalchemy.exc import ProgrammingError
    for rol, tabla in [("sm360_reader", "ingest_keys"), ("sm360_ingest", "service_tokens"),
                       ("tabi_runtime", "ingest_keys"), ("tabi_api", "service_tokens")]:
        with engines[rol].begin() as conn, pytest.raises(ProgrammingError):
            conn.execute(text(f"SELECT 1 FROM sm360.{tabla}"))


# ------------------------------------------------------------------------ API
@pytest.fixture(scope="module")
def client(database, credenciales, monkeypatch_module):
    from fastapi.testclient import TestClient

    from sm360core import api
    from sm360core.config import get_settings
    for var, rol in [("SM360_INGEST_DATABASE_URL", "sm360_ingest"), ("SM360_READER_DATABASE_URL", "sm360_reader")]:
        monkeypatch_module.setenv(var, database["role_url"](rol).render_as_string(hide_password=False))
    get_settings.cache_clear()
    api._engines.clear()
    yield TestClient(api.app)
    for e in api._engines.values():
        e.dispose()
    api._engines.clear()
    get_settings.cache_clear()


@pytest.fixture(scope="module")
def monkeypatch_module():
    mp = pytest.MonkeyPatch()
    yield mp
    mp.undo()


def _auth(cred):
    return {"Authorization": f"Bearer {cred}"}


def test_api_exige_credencial_valida(client, credenciales):
    url = f"/v1/collections/open-items?as_of={AS_OF}"
    assert client.get(url).status_code == 401
    assert client.get(url, headers=_auth(credenciales["revocado"])).status_code == 401
    assert client.get(url, headers=_auth(credenciales["ingesta"])).status_code == 401  # llave de ingesta no lee
    assert client.post("/v1/ingest/batch", headers=_auth(credenciales["token"]),
                       json={"source_system": "x", "as_of": str(AS_OF)}).status_code == 401  # token no escribe


def test_api_el_token_fija_la_empresa(client, credenciales):
    propio = client.get(f"/v1/collections/open-items?as_of={AS_OF}", headers=_auth(credenciales["token"])).json()
    otro = client.get(f"/v1/collections/open-items?as_of={AS_OF}&customer_code=C-PL02",
                      headers={**_auth(credenciales["token_otro"]), "X-Tenant-Id": DEMO}).json()
    assert propio["totals"]["open_amount"] > 0
    assert otro["items"] == [] and otro["totals"]["open_amount"] == 0


def test_api_metricas_responden_contrato(client, credenciales):
    h = _auth(credenciales["token"])
    f = client.get("/v1/collections/freshness", headers=h).json()
    assert set(f) >= {"tenant_id", "last_sync_at", "last_snapshot_date", "source_system", "status"}
    pb = client.get(f"/v1/collections/payment-behavior?as_of={AS_OF}&customer_code=C-PL01", headers=h).json()
    assert [i["customer_code"] for i in pb["items"]] == ["C-PL01"]
    assert client.get(f"/v1/collections/documents/status?as_of={AS_OF}&doc_entries=1,2",
                      headers=h).status_code == 200
    assert client.get(f"/v1/collections/documents/status?as_of={AS_OF}&doc_entries=1;drop",
                      headers=h).status_code == 422
    assert client.get(f"/v1/collections/open-items?as_of={AS_OF}&cursor=-1", headers=h).status_code == 422
    muchos = ",".join(str(i) for i in range(1, 502))
    assert client.get(f"/v1/collections/documents/status?as_of={AS_OF}&doc_entries={muchos}",
                      headers=h).status_code == 422


def test_api_ingesta_lote_y_foto(client, credenciales, engines):
    dia = AS_OF + timedelta(days=1)
    lote = {"source_system": "PRUEBA", "as_of": str(dia),
            "customers": [{"customer_code": "C-NEW", "customer_name": "Cliente Nuevo SpA"}],
            "documents": [{"doc_entry": 900001, "doc_type": "INVOICE", "doc_num": 1, "customer_code": "C-NEW",
                           "doc_date": str(AS_OF), "due_date": str(AS_OF), "total_amount": 1000,
                           "paid_to_date": 0}]}
    r = client.post("/v1/ingest/batch", headers=_auth(credenciales["ingesta"]), json=lote)
    assert r.status_code == 200, r.text
    assert r.json()["documents"] == 1 and r.json()["snapshot_rows"] > 0
    item = client.get(f"/v1/collections/open-items?as_of={dia}&customer_code=C-NEW",
                      headers=_auth(credenciales["token"])).json()["items"]
    assert item[0]["days_overdue"] == 1 and item[0]["bucket"] == "1-30"
    with tenant_transaction(engines["sm360_reader"], DEMO_OTRO) as conn:
        assert conn.execute(text("SELECT count(*) FROM sm360.customers")).scalar() == 0


def test_api_rechaza_documento_invalido(client, credenciales):
    lote = {"source_system": "PRUEBA", "as_of": str(AS_OF),
            "documents": [{"doc_entry": 1, "doc_type": "PAGO", "doc_num": 1, "customer_code": "X",
                           "doc_date": str(AS_OF), "due_date": str(AS_OF), "total_amount": 1, "paid_to_date": 0}]}
    assert client.post("/v1/ingest/batch", headers=_auth(credenciales["ingesta"]), json=lote).status_code == 422
