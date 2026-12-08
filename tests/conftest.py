"""Infraestructura de pruebas contra un PostgreSQL real.

Requiere TABI_TEST_PG_SUPERUSER_URL, p. ej.:
    postgresql+psycopg://tabi_test_su:clave@localhost:55432/postgres

Por cada sesión de pytest se crea una base temporal, se ejecutan
db/bootstrap_roles.sql y las migraciones de Alembic (como tabi_owner),
se cargan dos empresas de prueba y al final se elimina la base.
"""

import hashlib
import os
import secrets
import uuid
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, pool, text
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parent.parent
ROLES = ["tabi_owner", "tabi_runtime", "tabi_api", "tabi_admin", "sm360_ingest", "sm360_reader"]
SETTING_BY_ROLE = {
    "tabi_owner": "owner_pw", "tabi_runtime": "runtime_pw", "tabi_api": "api_pw",
    "tabi_admin": "admin_pw", "sm360_ingest": "ingest_pw", "sm360_reader": "reader_pw",
}
TENANT_A = "empresa-a"
TENANT_B = "empresa-b"


def sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


@pytest.fixture(scope="session")
def superuser_url():
    url = os.environ.get("TABI_TEST_PG_SUPERUSER_URL")
    if not url:
        pytest.skip("Falta TABI_TEST_PG_SUPERUSER_URL: las pruebas de base de datos no se ejecutaron.")
    return make_url(url)


@pytest.fixture(scope="session")
def database(superuser_url):
    db_name = f"tabi_test_{secrets.token_hex(4)}"
    passwords = {role: secrets.token_hex(16) for role in ROLES}

    admin = create_engine(superuser_url, poolclass=pool.NullPool, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{db_name}"'))

    su_db_url = superuser_url.set(database=db_name)
    su_engine = create_engine(su_db_url, poolclass=pool.NullPool)
    with su_engine.begin() as conn:
        raw = conn.connection.driver_connection
        for role, setting in SETTING_BY_ROLE.items():
            raw.execute(f"SET tabi_bootstrap.{setting} = '{passwords[role]}'")
        raw.execute((ROOT / "db" / "bootstrap_roles.sql").read_text(encoding="utf-8"))
    su_engine.dispose()

    def role_url(role: str):
        return superuser_url.set(username=role, password=passwords[role], database=db_name)

    os.environ["TABI_MIGRATIONS_DATABASE_URL"] = role_url("tabi_owner").render_as_string(hide_password=False)
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    command.upgrade(cfg, "head")

    yield {"name": db_name, "role_url": role_url, "superuser_url": su_db_url}

    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE "{db_name}" WITH (FORCE)'))
    admin.dispose()


@pytest.fixture(scope="session")
def engines(database):
    created = {role: create_engine(database["role_url"](role), poolclass=pool.NullPool) for role in ROLES}
    yield created
    for engine in created.values():
        engine.dispose()


@pytest.fixture(scope="session")
def seed(engines):
    """Dos empresas, cada una con un agente, una ejecución y un hallazgo abierto."""
    ids = {}
    with engines["tabi_admin"].begin() as conn:
        conn.execute(text("""
            INSERT INTO tabi.agent_definitions (agent_code, agent_version, purpose, business_process,
                                                rules, tools, action_templates)
            VALUES ('COLLECTIONS', '0.1.0', 'Cobranzas', 'COLLECTIONS', '{}',
                    ARRAY['sm360.collections.read'], ARRAY['LLAMADA_SEGUIMIENTO'])
        """))
        for tenant in (TENANT_A, TENANT_B):
            conn.execute(text("INSERT INTO tabi.tenants (tenant_id, legal_name) VALUES (:t, :n)"),
                         {"t": tenant, "n": f"Empresa sintética {tenant}"})
            instance = conn.execute(text("""
                INSERT INTO tabi.agent_instances (tenant_id, agent_code, agent_version, data_sources,
                                                  rule_params, human_owner_email, updated_by)
                VALUES (:t, 'COLLECTIONS', '0.1.0', ARRAY['sm360'], '{}', 'jefe@example.com', 'seed')
                RETURNING agent_instance_id
            """), {"t": tenant}).scalar_one()
            run = conn.execute(text("""
                INSERT INTO tabi.agent_runs (tenant_id, agent_instance_id, agent_version, trigger, status)
                VALUES (:t, :i, '0.1.0', 'manual', 'succeeded') RETURNING run_id
            """), {"t": tenant, "i": instance}).scalar_one()
            finding = insert_finding(conn, tenant, instance, key=sha(f"{tenant}-cliente-1"))
            ids[tenant] = {"instance": instance, "run": run, "finding": finding}
    return ids


def insert_finding(conn, tenant, instance, key, status="OPEN"):
    return conn.execute(text("""
        INSERT INTO tabi.findings (finding_key, tenant_id, agent_instance_id, rule_id, business_process,
                                   entity_type, entity_id, indicator, severity, status,
                                   resolution_criteria, currency, impact_method, current_payload)
        VALUES (:k, :t, :i, 'COB-R1', 'COLLECTIONS', 'CUSTOMER', 'C001', 'saldo_vencido_cliente',
                'HIGH', :s, '{}', 'CLP', 'prueba', '{}')
        RETURNING finding_id
    """), {"k": key, "t": tenant, "i": instance, "s": status}).scalar_one()


def new_uuid() -> str:
    return str(uuid.uuid4())
