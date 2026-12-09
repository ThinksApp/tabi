"""Pruebas de aislamiento entre empresas, mínimo privilegio e integridad.

Criterio de salida de la Fase 2a (docs/02 §11): todas en verde.
"""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError

from conftest import TENANT_A, TENANT_B, insert_finding, sha
from tabi.db import InvalidTenantError, tenant_transaction

APP_ROLES = ["tabi_runtime", "tabi_api", "sm360_ingest", "sm360_reader"]


# ---------------------------------------------------------------------------
# Cobertura de RLS
# ---------------------------------------------------------------------------
def test_toda_tabla_con_tenant_tiene_rls_forzado(engines, seed):
    with engines["tabi_admin"].connect() as conn:
        rows = conn.execute(text("""
            SELECT n.nspname || '.' || c.relname AS tabla, c.relrowsecurity, c.relforcerowsecurity
              FROM pg_class c
              JOIN pg_namespace n ON n.oid = c.relnamespace
              JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'tenant_id' AND NOT a.attisdropped
             WHERE n.nspname IN ('tabi', 'sm360') AND c.relkind IN ('r', 'p') AND NOT c.relispartition
        """)).all()
    sin_rls = [r.tabla for r in rows if not (r.relrowsecurity and r.relforcerowsecurity)]
    # Excepciones documentadas (migraciones 0001 y 0002): credenciales que se consultan antes
    # de conocer el tenant. Ningún rol de aplicación las lee salvo el que las verifica.
    assert sorted(sin_rls) == ["sm360.ingest_keys", "sm360.service_tokens", "tabi.integration_keys"]
    assert len(rows) >= 18


def test_ningun_rol_de_aplicacion_es_superusuario_ni_omite_rls(engines):
    with engines["tabi_admin"].connect() as conn:
        rows = conn.execute(text(
            "SELECT rolname, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb FROM pg_roles "
            "WHERE rolname = ANY(:r)"), {"r": APP_ROLES + ["tabi_owner"]}).all()
    assert len(rows) == 5
    for r in rows:
        assert not (r.rolsuper or r.rolbypassrls or r.rolcreaterole or r.rolcreatedb), r.rolname


# ---------------------------------------------------------------------------
# Aislamiento de lectura y escritura
# ---------------------------------------------------------------------------
def test_runtime_solo_ve_su_empresa(engines, seed):
    with tenant_transaction(engines["tabi_runtime"], TENANT_A) as conn:
        tenants = conn.execute(text("SELECT DISTINCT tenant_id FROM tabi.findings")).scalars().all()
        instancias = conn.execute(text("SELECT count(*) FROM tabi.agent_instances")).scalar_one()
        empresas = conn.execute(text("SELECT tenant_id FROM tabi.tenants")).scalars().all()
    assert tenants == [TENANT_A]
    assert instancias == 1
    assert empresas == [TENANT_A]


def test_hallazgo_de_otra_empresa_es_invisible_por_id(engines, seed):
    otro = seed[TENANT_B]["finding"]
    with tenant_transaction(engines["tabi_api"], TENANT_A) as conn:
        fila = conn.execute(text("SELECT * FROM tabi.findings WHERE finding_id = :f"), {"f": otro}).first()
    assert fila is None


def test_sin_tenant_no_se_ve_nada(engines, seed):
    for role in ("tabi_runtime", "tabi_api"):
        with engines[role].connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM tabi.findings")).scalar_one() == 0
            assert conn.execute(text("SELECT count(*) FROM tabi.tenants")).scalar_one() == 0


def test_no_se_puede_escribir_en_otra_empresa(engines, seed):
    with pytest.raises(ProgrammingError, match="row-level security"):
        with tenant_transaction(engines["tabi_runtime"], TENANT_A) as conn:
            insert_finding(conn, TENANT_B, seed[TENANT_B]["instance"], key=sha("intruso"))


def test_no_se_puede_mover_un_registro_a_otra_empresa(engines, seed):
    with pytest.raises(ProgrammingError, match="row-level security"):
        with tenant_transaction(engines["tabi_runtime"], TENANT_A) as conn:
            conn.execute(text("UPDATE tabi.findings SET tenant_id = :b WHERE finding_id = :f"),
                         {"b": TENANT_B, "f": seed[TENANT_A]["finding"]})


def test_update_sobre_otra_empresa_no_afecta_filas(engines, seed):
    with tenant_transaction(engines["tabi_runtime"], TENANT_A) as conn:
        result = conn.execute(text("UPDATE tabi.findings SET priority_score = 99 WHERE finding_id = :f"),
                              {"f": seed[TENANT_B]["finding"]})
    assert result.rowcount == 0


def test_sm360_aislado_por_empresa(engines, seed):
    with tenant_transaction(engines["sm360_ingest"], TENANT_B) as conn:
        conn.execute(text("""
            INSERT INTO sm360.ar_snapshots (tenant_id, snapshot_date, doc_type, doc_entry, customer_code,
                                            due_date, open_amount, days_overdue, bucket)
            VALUES (:t, DATE '2026-12-01', 'INVOICE', 1, 'C001', DATE '2026-10-01', 1000, 61, '61-90')
        """), {"t": TENANT_B})
    with tenant_transaction(engines["sm360_reader"], TENANT_A) as conn:
        assert conn.execute(text("SELECT count(*) FROM sm360.ar_snapshots")).scalar_one() == 0
    with tenant_transaction(engines["sm360_reader"], TENANT_B) as conn:
        assert conn.execute(text("SELECT count(*) FROM sm360.ar_snapshots")).scalar_one() == 1


def test_particion_no_es_accesible_directamente(engines, seed):
    with pytest.raises(ProgrammingError, match="permission denied"):
        with engines["sm360_reader"].connect() as conn:
            conn.execute(text("SELECT count(*) FROM sm360.ar_snapshots_default"))


# ---------------------------------------------------------------------------
# El tenant no se filtra entre transacciones de una conexión reutilizada
# ---------------------------------------------------------------------------
def test_tenant_no_persiste_tras_la_transaccion(engines, seed, database):
    from sqlalchemy import create_engine

    # Pool de una sola conexión: obliga a reutilizar la misma conexión física.
    pooled = create_engine(database["role_url"]("tabi_runtime"), pool_size=1, max_overflow=0)
    try:
        with tenant_transaction(pooled, TENANT_A) as conn:
            pid_a = conn.execute(text("SELECT pg_backend_pid()")).scalar_one()
            assert conn.execute(text("SELECT count(*) FROM tabi.findings")).scalar_one() == 1
        with pooled.connect() as conn:
            assert conn.execute(text("SELECT pg_backend_pid()")).scalar_one() == pid_a
            assert conn.execute(text("SELECT tabi.current_tenant()")).scalar_one() is None
            assert conn.execute(text("SELECT count(*) FROM tabi.findings")).scalar_one() == 0
    finally:
        pooled.dispose()


@pytest.mark.parametrize("malo", ["", "A", "empresa_a", "x' OR '1'='1", "a" * 51, None])
def test_tenant_id_invalido_se_rechaza(engines, malo):
    with pytest.raises(InvalidTenantError):
        with tenant_transaction(engines["tabi_runtime"], malo):
            pass


# ---------------------------------------------------------------------------
# Mínimo privilegio: los agentes no amplían sus permisos
# ---------------------------------------------------------------------------
def test_runtime_no_puede_cambiar_su_autonomia(engines, seed):
    with pytest.raises(ProgrammingError, match="permission denied"):
        with tenant_transaction(engines["tabi_runtime"], TENANT_A) as conn:
            conn.execute(text("UPDATE tabi.agent_instances SET autonomy_level = 4"))


def test_runtime_no_puede_cambiar_su_presupuesto_ni_acciones_automaticas(engines, seed):
    with pytest.raises(ProgrammingError, match="permission denied"):
        with tenant_transaction(engines["tabi_runtime"], TENANT_A) as conn:
            conn.execute(text("UPDATE tabi.agent_instances SET allowed_auto_actions = ARRAY['PROPONER_CONVENIO']"))


def test_api_puede_suspender_pero_no_cambiar_autonomia(engines, seed):
    with tenant_transaction(engines["tabi_api"], TENANT_A) as conn:
        n = conn.execute(text("""
            UPDATE tabi.agent_instances
               SET status = 'suspended', suspended_reason = 'prueba', updated_by = 'test', updated_at = now()
        """)).rowcount
    assert n == 1
    with tenant_transaction(engines["tabi_api"], TENANT_A) as conn:
        conn.execute(text("UPDATE tabi.agent_instances SET status = 'active', suspended_reason = NULL"))
    with pytest.raises(ProgrammingError, match="permission denied"):
        with tenant_transaction(engines["tabi_api"], TENANT_A) as conn:
            conn.execute(text("UPDATE tabi.agent_instances SET autonomy_level = 4"))


def test_suspension_exige_motivo(engines, seed):
    with pytest.raises(IntegrityError):
        with tenant_transaction(engines["tabi_api"], TENANT_A) as conn:
            conn.execute(text("UPDATE tabi.agent_instances SET status = 'suspended', suspended_reason = NULL"))


def test_roles_sm360_no_acceden_a_tabi(engines, seed):
    with pytest.raises(ProgrammingError, match="permission denied"):
        with tenant_transaction(engines["sm360_reader"], TENANT_A) as conn:
            conn.execute(text("SELECT count(*) FROM tabi.findings"))


def test_runtime_no_lee_claves_de_integracion(engines, seed):
    with pytest.raises(ProgrammingError, match="permission denied"):
        with engines["tabi_runtime"].connect() as conn:
            conn.execute(text("SELECT count(*) FROM tabi.integration_keys"))


# ---------------------------------------------------------------------------
# Idempotencia y reglas de negocio en la base
# ---------------------------------------------------------------------------
def test_un_solo_hallazgo_abierto_por_clave(engines, seed):
    clave = sha(f"{TENANT_A}-cliente-1")
    with pytest.raises(IntegrityError, match="findings_open_key"):
        with tenant_transaction(engines["tabi_runtime"], TENANT_A) as conn:
            insert_finding(conn, TENANT_A, seed[TENANT_A]["instance"], key=clave)


def test_misma_clave_en_otra_empresa_no_choca(engines, seed):
    clave = sha(f"{TENANT_A}-cliente-1")
    with tenant_transaction(engines["tabi_runtime"], TENANT_B) as conn:
        nuevo = insert_finding(conn, TENANT_B, seed[TENANT_B]["instance"], key=clave)
    assert nuevo


def test_hallazgo_cerrado_permite_reapertura_como_recurrente(engines, seed):
    clave = sha(f"{TENANT_A}-recurrente")
    with tenant_transaction(engines["tabi_runtime"], TENANT_A) as conn:
        original = insert_finding(conn, TENANT_A, seed[TENANT_A]["instance"], key=clave, status="RESOLVED")
        recurrente = insert_finding(conn, TENANT_A, seed[TENANT_A]["instance"], key=clave)
        conn.execute(text("UPDATE tabi.findings SET recurrence_of = :o WHERE finding_id = :r"),
                     {"o": original, "r": recurrente})
    assert original != recurrente


def test_descartar_exige_motivo(engines, seed):
    with pytest.raises(IntegrityError):
        with tenant_transaction(engines["tabi_runtime"], TENANT_A) as conn:
            conn.execute(text("UPDATE tabi.findings SET status = 'DISMISSED' WHERE finding_id = :f"),
                         {"f": seed[TENANT_A]["finding"]})


def test_accion_externa_exige_aprobacion_humana(engines, seed):
    with pytest.raises(IntegrityError, match="check"):
        with tenant_transaction(engines["tabi_runtime"], TENANT_A) as conn:
            conn.execute(text("""
                INSERT INTO tabi.actions (action_key, tenant_id, finding_id, action_template, kind,
                                          external_effect, autonomy_level, requires_approval,
                                          owner_email, due_date, payload)
                VALUES (:k, :t, :f, 'PROPONER_CONVENIO', 'TASK', true, 3, false,
                        'jefe@example.com', DATE '2026-12-31', '{}')
            """), {"k": sha("externa"), "t": TENANT_A, "f": seed[TENANT_A]["finding"]})


def test_accion_duplicada_se_rechaza(engines, seed):
    params = {"k": sha("accion-unica"), "t": TENANT_A, "f": seed[TENANT_A]["finding"]}
    sql = text("""
        INSERT INTO tabi.actions (action_key, tenant_id, finding_id, action_template, kind,
                                  autonomy_level, requires_approval, owner_email, due_date, payload)
        VALUES (:k, :t, :f, 'LLAMADA_SEGUIMIENTO', 'TASK', 2, true, 'jefe@example.com', DATE '2026-12-31', '{}')
    """)
    with tenant_transaction(engines["tabi_runtime"], TENANT_A) as conn:
        conn.execute(sql, params)
    with pytest.raises(IntegrityError, match="action_key"):
        with tenant_transaction(engines["tabi_runtime"], TENANT_A) as conn:
            conn.execute(sql, params)


def test_una_sola_ejecucion_activa_por_agente(engines, seed):
    sql = text("""
        INSERT INTO tabi.agent_runs (tenant_id, agent_instance_id, agent_version, trigger, status)
        VALUES (:t, :i, '0.1.0', 'schedule', 'queued')
    """)
    params = {"t": TENANT_A, "i": seed[TENANT_A]["instance"]}
    with tenant_transaction(engines["tabi_runtime"], TENANT_A) as conn:
        conn.execute(sql, params)
    with pytest.raises(IntegrityError, match="agent_runs_one_active"):
        with tenant_transaction(engines["tabi_runtime"], TENANT_A) as conn:
            conn.execute(sql, params)


# ---------------------------------------------------------------------------
# Auditoría: solo inserción y encadenada por empresa
# ---------------------------------------------------------------------------
def _auditar(engine, tenant, objeto):
    with tenant_transaction(engine, tenant) as conn:
        conn.execute(text("""
            INSERT INTO tabi.audit_log (tenant_id, actor, action, object_type, object_id, prev_hash, row_hash)
            VALUES (:t, 'agent:test', 'finding.detected', 'finding', :o, repeat('0', 64), repeat('f', 64))
        """), {"t": tenant, "o": objeto})


def test_auditoria_encadenada_por_empresa(engines, seed):
    _auditar(engines["tabi_runtime"], TENANT_A, "a1")
    _auditar(engines["tabi_runtime"], TENANT_B, "b1")
    _auditar(engines["tabi_runtime"], TENANT_A, "a2")
    with tenant_transaction(engines["tabi_runtime"], TENANT_A) as conn:
        filas = conn.execute(text(
            "SELECT object_id, prev_hash, row_hash FROM tabi.audit_log ORDER BY audit_id")).all()
    assert [f.object_id for f in filas] == ["a1", "a2"]
    assert filas[0].prev_hash is None                    # el valor enviado por el cliente se ignora
    assert filas[1].prev_hash == filas[0].row_hash       # cadena dentro de la empresa
    assert filas[0].row_hash != "f" * 64


@pytest.mark.parametrize("role", ["tabi_runtime", "tabi_api", "tabi_admin", "tabi_owner"])
def test_auditoria_no_se_puede_modificar_ni_borrar(engines, seed, role):
    _auditar(engines["tabi_runtime"], TENANT_A, f"inmutable-{role}")
    for sentencia in ("UPDATE tabi.audit_log SET actor = 'otro'",
                      "DELETE FROM tabi.audit_log",
                      "TRUNCATE tabi.audit_log"):
        with pytest.raises(DBAPIError):
            with tenant_transaction(engines[role], TENANT_A) as conn:
                conn.execute(text(sentencia))
    with tenant_transaction(engines["tabi_runtime"], TENANT_A) as conn:
        assert conn.execute(text(
            "SELECT count(*) FROM tabi.audit_log WHERE actor = 'agent:test'")).scalar_one() >= 1
