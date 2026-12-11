"""API firmada para ThinksFlow (Fase 2c-2): seguridad HMAC, idempotencia y ciclo de una acción."""

import json
import secrets
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text

from tabi.security import encrypt, new_integration_secret, new_master_key, sign

ROOT = Path(__file__).resolve().parent.parent
T, OTRA = "tf-api", "tf-otra"
SCHEMA = json.loads((ROOT / "contracts" / "action.v1.schema.json").read_text(encoding="utf-8"))


def sha(v: str) -> str:
    import hashlib
    return hashlib.sha256(v.encode()).hexdigest()


@pytest.fixture(scope="module")
def api(engines, database, seed):
    from fastapi.testclient import TestClient

    from tabi.api import deps
    from tabi.api.main import app
    from tabi.config import get_settings
    master = new_master_key()
    mp = pytest.MonkeyPatch()
    mp.setenv("TABI_DATABASE_URL", database["role_url"]("tabi_api").render_as_string(hide_password=False))
    mp.setenv("TABI_SECRETS_KEY", master)
    mp.setenv("TABI_FEED_LAG_SECONDS", "0")
    get_settings.cache_clear()
    deps.reset_engine()

    keys, ids = {}, {}
    with engines["tabi_admin"].begin() as conn:
        for tenant in (T, OTRA):
            conn.execute(text("INSERT INTO tabi.tenants (tenant_id, legal_name) VALUES (:t, 'Prueba API')"), {"t": tenant})
            inst = conn.execute(text("""
                INSERT INTO tabi.agent_instances (tenant_id, agent_code, agent_version, data_sources, rule_params,
                                                  human_owner_email, updated_by)
                VALUES (:t, 'COLLECTIONS', '1.0.0', ARRAY['sm360'], '{}', 'jefa@demo.invalid', 'prueba')
                RETURNING agent_instance_id
            """), {"t": tenant}).scalar_one()
            run = conn.execute(text("""
                INSERT INTO tabi.agent_runs (tenant_id, agent_instance_id, agent_version, trigger, status)
                VALUES (:t, :i, '1.0.0', 'manual', 'succeeded') RETURNING run_id
            """), {"t": tenant, "i": inst}).scalar_one()
            ids[tenant] = {"instance": str(inst), "actions": [], "findings": []}
            for n in range(5):
                f = conn.execute(text("""
                    INSERT INTO tabi.findings (finding_key, tenant_id, agent_instance_id, rule_id, business_process,
                           entity_type, entity_id, indicator, severity, resolution_criteria, impact_potential,
                           impact_estimated, currency, impact_method, current_payload)
                    VALUES (:k, :t, :i, 'COB-R1', 'COLLECTIONS', 'CUSTOMER', :e, 'saldo_vencido_cliente', 'HIGH',
                            '{}', 5000000, 3500000, 'CLP', 'prueba', '{}')
                    RETURNING finding_id
                """), {"k": sha(f"{tenant}{n}"), "t": tenant, "i": inst, "e": f"C-{n}"}).scalar_one()
                a = conn.execute(text("""
                    INSERT INTO tabi.actions (action_key, tenant_id, finding_id, action_template, kind, external_effect,
                           autonomy_level, requires_approval, owner_email, due_date, payload)
                    VALUES (:k, :t, :f, :tpl, 'TASK', :ext, 2, true, 'jefa@demo.invalid', '2099-12-31',
                            CAST(:p AS jsonb))
                    RETURNING action_id
                """), {"k": sha(f"a{tenant}{n}"), "t": tenant, "f": f,
                       "tpl": "LLAMADA_SEGUIMIENTO" if n % 2 else "CORREO_RECORDATORIO_INTERNO", "ext": bool(n % 2),
                       "p": json.dumps({"title": f"Cobranza C-{n}", "description": "Prueba", "severity": "HIGH",
                                        "evidence_refs": [f"doc:INVOICE:{n}"]})}).scalar_one()
                ids[tenant]["actions"].append(str(a))
                ids[tenant]["findings"].append(str(f))
        for name, tenant, client, scopes, status in [
            ("tf", T, "thinksflow", ["tf.actions"], "active"),
            ("admin", T, "admin", ["admin"], "active"),
            ("tf_otra", OTRA, "thinksflow", ["tf.actions"], "active"),
            ("revocada", T, "thinksflow", ["tf.actions"], "revoked"),
        ]:
            key_id, secret = new_integration_secret()
            conn.execute(text("""
                INSERT INTO tabi.integration_keys (key_id, tenant_id, client_system, scopes, secret_enc, status)
                VALUES (:k, :t, :c, :s, :e, :st)
            """), {"k": key_id, "t": tenant, "c": client, "s": scopes, "e": encrypt(master, secret), "st": status})
            keys[name] = (key_id, secret)
    yield {"client": TestClient(app), "keys": keys, "ids": ids}
    deps.reset_engine()
    get_settings.cache_clear()
    mp.undo()


def call(api, method, path, key="tf", body=None, *, idem=None, ts=None, nonce=None, sig_body=None, headers=None):
    key_id, secret = api["keys"][key]
    data = json.dumps(body).encode() if body is not None else b""
    ts = str(int(time.time())) if ts is None else ts
    nonce = nonce or secrets.token_hex(16)
    h = {"X-TABI-Key-Id": key_id, "X-TABI-Timestamp": ts, "X-TABI-Nonce": nonce,
         "X-TABI-Signature": sign(secret, method, path, ts, nonce, data if sig_body is None else sig_body),
         "Content-Type": "application/json"}
    if method == "POST":
        h["Idempotency-Key"] = idem or str(uuid.uuid4())
    h.update(headers or {})
    return api["client"].request(method, path, content=data, headers=h)


def feed(api, key="tf", limit=100):
    items, cursor = [], ""
    while True:
        r = call(api, "GET", f"/v1/tf/actions?limit={limit}" + (f"&cursor={cursor}" if cursor else ""), key)
        assert r.status_code == 200, r.text
        items += r.json()["items"]
        cursor = r.json()["next_cursor"]
        if not r.json()["has_more"]:
            return items, cursor


# ------------------------------------------------------------------ seguridad
def test_sin_firma_o_firma_invalida(api):
    c = api["client"]
    assert c.get("/v1/tf/actions").status_code == 401
    assert call(api, "GET", "/v1/tf/actions", headers={"X-TABI-Signature": "0" * 64}).status_code == 401
    assert call(api, "GET", "/v1/tf/actions", "revocada").status_code == 401
    assert call(api, "GET", "/v1/tf/actions", ts=str(int(time.time()) - 305)).status_code == 401
    assert call(api, "GET", "/v1/tf/actions", ts=str(int(time.time()) + 305)).status_code == 401
    falsa = ("tk_" + "a" * 12, "secreto")
    api["keys"]["falsa"] = falsa
    assert call(api, "GET", "/v1/tf/actions", "falsa").status_code == 401


def test_nonce_no_se_puede_reutilizar(api):
    nonce = secrets.token_hex(16)
    assert call(api, "GET", "/v1/tf/actions", nonce=nonce).status_code == 200
    assert call(api, "GET", "/v1/tf/actions", nonce=nonce).status_code == 401


def test_cuerpo_alterado_se_rechaza(api):
    a = api["ids"][T]["actions"][0]
    body = {"decision": "APPROVE", "decided_by": "jefa@demo.invalid", "expected_version": 1}
    otro = json.dumps({**body, "decision": "REJECT"}).encode()
    assert call(api, "POST", f"/v1/tf/actions/{a}/decision", body=body, sig_body=otro).status_code == 401


def test_scopes_separados(api):
    assert call(api, "GET", "/v1/admin/findings", "tf").status_code == 401
    assert call(api, "GET", "/v1/tf/actions", "admin").status_code == 401
    assert call(api, "GET", "/v1/admin/findings", "admin").status_code == 200


# ---------------------------------------------------------------------- feed
def test_feed_paginado_aislado_y_con_contrato(api):
    items, _ = feed(api, limit=2)
    assert sorted(i["action_id"] for i in items) == sorted(api["ids"][T]["actions"])
    for i in items:
        assert set(SCHEMA["required"]) <= set(i) <= set(SCHEMA["properties"])
        assert i["tenant_id"] == T and i["priority"] == "ALTA" and i["status"] == "PROPOSED"
        assert i["external_effect"] == (i["action_template"] == "LLAMADA_SEGUIMIENTO")
    otra, _ = feed(api, "tf_otra")
    assert {i["tenant_id"] for i in otra} == {OTRA}
    assert call(api, "GET", "/v1/tf/actions?cursor=basura").status_code == 422


# ------------------------------------------------------------- ciclo completo
def test_aprobacion_idempotente_y_concurrencia_optimista(api, engines):
    a = api["ids"][T]["actions"][1]
    body = {"decision": "APPROVE", "decided_by": "jefa@demo.invalid", "expected_version": 1,
            "owner_email": "vendedor@demo.invalid"}
    idem = str(uuid.uuid4())
    r1 = call(api, "POST", f"/v1/tf/actions/{a}/decision", body=body, idem=idem)
    assert r1.status_code == 200, r1.text
    assert r1.json()["status"] == "APPROVED" and r1.json()["version"] == 2
    assert r1.json()["owner"]["email"] == "vendedor@demo.invalid"
    r2 = call(api, "POST", f"/v1/tf/actions/{a}/decision", body=body, idem=idem)  # reintento de red
    assert r2.status_code == 200 and r2.json() == r1.json() and r2.headers.get("Idempotent-Replay") == "true"
    assert call(api, "POST", f"/v1/tf/actions/{a}/decision", body={**body, "decision": "REJECT", "reason": "x"},
                idem=idem).status_code == 422                                  # misma clave, otro contenido
    assert call(api, "POST", f"/v1/tf/actions/{a}/decision", body=body).status_code == 409   # ya decidida
    with engines["tabi_admin"].connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM tabi.approvals WHERE action_id = :a"), {"a": a}).scalar() == 1
        assert conn.execute(text("SELECT f.status FROM tabi.findings f JOIN tabi.actions a USING (finding_id) "
                                 "WHERE a.action_id = :a"), {"a": a}).scalar() == "IN_PROGRESS"


def test_version_desactualizada_y_rechazo(api):
    a = api["ids"][T]["actions"][2]
    r = call(api, "POST", f"/v1/tf/actions/{a}/decision",
             body={"decision": "APPROVE", "decided_by": "jefa@demo.invalid", "expected_version": 7})
    assert r.status_code == 409 and r.json()["version"] == 1
    sin_motivo = {"decision": "REJECT", "decided_by": "jefa@demo.invalid", "expected_version": 1}
    assert call(api, "POST", f"/v1/tf/actions/{a}/decision", body=sin_motivo).status_code == 422
    r = call(api, "POST", f"/v1/tf/actions/{a}/decision", body={**sin_motivo, "reason": "Cliente ya pagó"})
    assert r.status_code == 200 and r.json()["status"] == "REJECTED"
    assert call(api, "POST", f"/v1/tf/actions/{a}/decision",
                body={**sin_motivo, "extra": 1, "reason": "x"}).status_code == 422   # campos desconocidos


def test_ack_y_eventos_hasta_ejecucion(api, engines):
    a = api["ids"][T]["actions"][1]  # aprobada en la prueba anterior
    p = api["ids"][T]["actions"][3]  # aún propuesta
    assert call(api, "POST", f"/v1/tf/actions/{p}/ack", body={"task_id": "TAR-9", "project_id": "POI-1"}).status_code == 409
    assert call(api, "POST", f"/v1/tf/actions/{p}/events",
                body={"event_type": "COMMENT_ADDED", "occurred_at": "2026-12-09T10:00:00Z",
                      "actor": "x@demo.invalid", "comment": "hola"}).status_code == 409
    r = call(api, "POST", f"/v1/tf/actions/{a}/ack", body={"task_id": "TAR-000123", "project_id": "POI-0042"})
    assert r.status_code == 200 and r.json()["status"] == "PENDING"
    assert r.json()["external_ref"] == {"system": "thinksflow", "task_id": "TAR-000123", "project_id": "POI-0042"}
    assert call(api, "POST", f"/v1/tf/actions/{a}/ack",
                body={"task_id": "TAR-000123", "project_id": "POI-0042"}).status_code == 200     # repetido
    assert call(api, "POST", f"/v1/tf/actions/{a}/ack",
                body={"task_id": "TAR-999", "project_id": "POI-0042"}).status_code == 409       # otra tarea

    ev = {"event_type": "STATUS_CHANGED", "occurred_at": "2026-12-09T10:00:00Z", "actor": "vendedor@demo.invalid"}
    r = call(api, "POST", f"/v1/tf/actions/{a}/events", body={**ev, "task_status": "En ejecución"})
    assert r.status_code == 202 and r.json()["action_status"] == "IN_PROGRESS"
    r = call(api, "POST", f"/v1/tf/actions/{a}/events", body={**ev, "task_status": "Completada"})
    assert r.json()["action_status"] == "EXECUTED"
    r = call(api, "POST", f"/v1/tf/actions/{a}/events", body={**ev, "task_status": "Pendiente"})
    assert r.json()["action_status"] == "EXECUTED"                      # estado terminal no retrocede
    sin_clave = call(api, "POST", f"/v1/tf/actions/{a}/events", body=ev, headers={"Idempotency-Key": "no-uuid"})
    assert sin_clave.status_code == 422
    with engines["tabi_admin"].connect() as conn:
        assert conn.execute(text("SELECT f.status FROM tabi.findings f JOIN tabi.actions a USING (finding_id) "
                                 "WHERE a.action_id = :a"), {"a": a}).scalar() == "PENDING_VERIFICATION"
        tipos = conn.execute(text("SELECT event_type FROM tabi.action_events WHERE action_id = :a ORDER BY event_id"),
                             {"a": a}).scalars().all()
    assert tipos[:2] == ["action.approved", "action.acknowledged"] and tipos.count("tf.status_changed") == 3


def test_feed_entrega_los_cambios(api):
    items, _ = feed(api)
    estado = {i["action_id"]: (i["status"], i["version"]) for i in items}
    ids = api["ids"][T]["actions"]
    assert estado[ids[1]][0] == "EXECUTED" and estado[ids[1]][1] >= 5
    assert estado[ids[2]][0] == "REJECTED"


def test_otra_empresa_no_ve_ni_modifica(api):
    a = api["ids"][T]["actions"][4]
    r = call(api, "POST", f"/v1/tf/actions/{a}/decision", "tf_otra",
             body={"decision": "APPROVE", "decided_by": "intruso@demo.invalid", "expected_version": 1})
    assert r.status_code == 404
    assert call(api, "GET", f"/v1/admin/findings/{api['ids'][T]['findings'][0]}/explain", "admin").status_code == 200


# ---------------------------------------------------------------------- admin
def test_admin_suspende_reanuda_y_encola(api, engines):
    inst = api["ids"][T]["instance"]
    assert call(api, "POST", f"/v1/admin/agents/{inst}/suspend", "admin", body={}).status_code == 422
    r = call(api, "POST", f"/v1/admin/agents/{inst}/suspend", "admin", body={"reason": "auditoría"})
    assert r.status_code == 200 and r.json()["status"] == "suspended"
    assert call(api, "POST", f"/v1/admin/agents/{inst}/resume", "admin").json()["status"] == "active"
    r1 = call(api, "POST", f"/v1/admin/agents/{inst}/runs", "admin")
    assert r1.status_code == 202 and r1.json()["run_id"]
    assert call(api, "POST", f"/v1/admin/agents/{inst}/runs", "admin").status_code == 409
    assert call(api, "GET", f"/v1/admin/runs/{r1.json()['run_id']}", "admin").json()["status"] == "queued"
    assert call(api, "POST", f"/v1/admin/agents/{api['ids'][OTRA]['instance']}/resume", "admin").status_code == 404
    with engines["tabi_admin"].connect() as conn:
        acciones = conn.execute(text("SELECT action FROM tabi.audit_log WHERE tenant_id = :t ORDER BY audit_id"),
                                {"t": T}).scalars().all()
    assert {"agent_instance.suspended", "agent_instance.resumed", "agent_run.queued", "action.approved"} <= set(acciones)


def test_admin_explica_un_hallazgo(api):
    f = api["ids"][T]["findings"][1]
    r = call(api, "GET", f"/v1/admin/findings/{f}/explain", "admin")
    assert r.status_code == 200
    body = r.json()
    assert body["finding"]["finding_id"] == f and body["responsible"] == "jefa@demo.invalid"
    assert body["actions"][0]["status"] == "EXECUTED" and body["actions"][0]["external_task_id"] == "TAR-000123"
    lista = call(api, "GET", "/v1/admin/findings?status=PENDING_VERIFICATION", "admin").json()["items"]
    assert [x["finding_id"] for x in lista] == [f]


# ------------------------------------------------------------------ vencidas (Fase 2d)
def test_regla_de_vencimiento_es_determinista():
    from datetime import date

    from tabi.agents.overdue import status_with_due_date
    hoy = date(2026, 12, 10)
    assert status_with_due_date("IN_PROGRESS", date(2026, 12, 9), hoy) == "OVERDUE"
    assert status_with_due_date("PENDING", date(2026, 12, 9), hoy) == "OVERDUE"
    assert status_with_due_date("IN_PROGRESS", date(2026, 12, 10), hoy) == "IN_PROGRESS"   # vence hoy: aún no
    assert status_with_due_date("EXECUTED", date(2026, 1, 1), hoy) == "EXECUTED"
    assert status_with_due_date("CANCELLED", date(2026, 1, 1), hoy) == "CANCELLED"


def test_accion_vencida_se_marca_y_no_retrocede(api, engines):
    from tabi.agents.overdue import mark_overdue
    from tabi.db import tenant_transaction
    a = api["ids"][T]["actions"][3]
    r = call(api, "POST", f"/v1/tf/actions/{a}/decision",
             body={"decision": "APPROVE", "decided_by": "jefa@demo.invalid", "expected_version": 1})
    assert r.status_code == 200, r.text
    assert call(api, "POST", f"/v1/tf/actions/{a}/ack", body={"task_id": "TAR-000777", "project_id": "POI-1"}).status_code == 200
    with tenant_transaction(engines["tabi_runtime"], T) as conn:
        assert a not in mark_overdue(conn)                                   # fecha compromiso futura
    with engines["tabi_admin"].begin() as conn:
        conn.execute(text("UPDATE tabi.actions SET due_date = current_date - 3 WHERE action_id = :a"), {"a": a})
    with tenant_transaction(engines["tabi_runtime"], OTRA) as conn:
        assert a not in mark_overdue(conn)                                   # otra empresa no la ve
    with tenant_transaction(engines["tabi_runtime"], T) as conn:
        assert mark_overdue(conn) == [a]
    with tenant_transaction(engines["tabi_runtime"], T) as conn:
        assert mark_overdue(conn) == []                                      # idempotente
    ev = {"event_type": "STATUS_CHANGED", "occurred_at": "2026-12-10T10:00:00Z", "actor": "vendedor@demo.invalid"}
    r = call(api, "POST", f"/v1/tf/actions/{a}/events", body={**ev, "task_status": "En ejecución"})
    assert r.status_code == 202 and r.json()["action_status"] == "OVERDUE"  # TF no la "desvence"
    r = call(api, "POST", f"/v1/tf/actions/{a}/events", body={**ev, "task_status": "Completada"})
    assert r.json()["action_status"] == "EXECUTED"
    with engines["tabi_admin"].connect() as conn:
        tipos = conn.execute(text("SELECT event_type FROM tabi.action_events WHERE action_id = :a ORDER BY event_id"),
                             {"a": a}).scalars().all()
        auditoria = conn.execute(text("SELECT count(*) FROM tabi.audit_log WHERE object_id = :a "
                                      "AND action = 'action.overdue' AND actor = 'system:overdue'"), {"a": a}).scalar()
    assert tipos.count("action.overdue") == 1 and auditoria == 1


def test_worker_marca_vencidas_de_empresas_listadas_sin_agente_programado(engines):
    from types import SimpleNamespace

    from tabi.worker.main import tick
    a = None
    with engines["tabi_admin"].begin() as conn:
        a = conn.execute(text("""UPDATE tabi.actions SET status = 'PENDING', due_date = current_date - 1
                                  WHERE action_id = (SELECT action_id FROM tabi.actions WHERE tenant_id = :t
                                                      AND status = 'PROPOSED' ORDER BY action_id LIMIT 1)
                              RETURNING action_id"""), {"t": OTRA}).scalar_one()
    sin_lista = SimpleNamespace(kill_switch_on=False, sm360_token_map=lambda: {}, tenant_list=lambda: [])
    tick(engines["tabi_runtime"], sin_lista)
    with engines["tabi_admin"].connect() as conn:
        assert conn.execute(text("SELECT status FROM tabi.actions WHERE action_id = :a"), {"a": a}).scalar() == "PENDING"
    tick(engines["tabi_runtime"], SimpleNamespace(kill_switch_on=True, sm360_token_map=lambda: {}, tenant_list=lambda: [OTRA]))
    with engines["tabi_admin"].connect() as conn:                       # interruptor general: no hace nada
        assert conn.execute(text("SELECT status FROM tabi.actions WHERE action_id = :a"), {"a": a}).scalar() == "PENDING"
    tick(engines["tabi_runtime"], SimpleNamespace(kill_switch_on=False, sm360_token_map=lambda: {}, tenant_list=lambda: [OTRA]))
    with engines["tabi_admin"].connect() as conn:
        assert conn.execute(text("SELECT status FROM tabi.actions WHERE action_id = :a"), {"a": a}).scalar() == "OVERDUE"


def test_tenant_list_une_configuracion_y_tokens(monkeypatch):
    from tabi.config import Settings
    s = Settings(database_url="postgresql://x", sm360_tokens="b=tok1, a=tok2", tenants="demo-cl, b ,")
    assert s.tenant_list() == ["a", "b", "demo-cl"]


def test_informe_semanal_requiere_permiso_y_respeta_la_empresa(engines, api):
    """docs/07 opción A: el adaptador trae el último informe con una llave con permiso reports.read."""
    from tabi.reports import weekly
    ruta = "/v1/tf/reports/latest"
    assert call(api, "GET", ruta).status_code == 401                 # la llave de TF aún no tiene el permiso
    with engines["tabi_admin"].begin() as conn:
        conn.execute(text("UPDATE tabi.integration_keys SET scopes = scopes || ARRAY['reports.read'] "
                          "WHERE key_id IN (:a, :b)"), {"a": api["keys"]["tf"][0], "b": api["keys"]["tf_otra"][0]})
    assert call(api, "GET", ruta).status_code == 404                 # todavía no hay informes
    r = weekly.generate(engines["tabi_runtime"], T, None)
    assert r["status"] == "succeeded"
    resp = call(api, "GET", ruta + "?include_html=true")
    assert resp.status_code == 200
    body = resp.json()
    assert body["report_id"] == r["report_id"] and body["figures"]["tenant"]["id"] == T
    assert body["data_reliable"] is False and "<!DOCTYPE html>" in body["html"]
    assert "html" not in call(api, "GET", ruta).json()
    # La otra empresa puede tener su propio informe (el worker lo genera desde el lunes 08:00), nunca el ajeno.
    otra = call(api, "GET", ruta, "tf_otra")
    assert otra.status_code in (200, 404)
    if otra.status_code == 200:
        assert otra.json()["figures"]["tenant"]["id"] == OTRA and otra.json()["report_id"] != r["report_id"]
