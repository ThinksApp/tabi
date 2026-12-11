"""Administración y operación manual de TABI (dentro del contenedor).

  python -m tabi.cli create-agent --tenant demo-cl --owner cobranzas@demo.invalid
  python -m tabi.cli run --tenant demo-cl [--simulate-now 2026-12-08T12:00:00+00:00]
  python -m tabi.cli findings --tenant demo-cl
  python -m tabi.cli create-integration-key --tenant demo-cl --client thinksflow --scopes tf.actions
  python -m tabi.cli revoke-integration-key --key-id tk_xxxxxxxxxxxx

--simulate-now solo se acepta en empresas demo-* (datos sintéticos congelados).
Variables: TABI_ADMIN_DATABASE_URL (create-agent), TABI_DATABASE_URL (rol runtime),
TABI_SM360_URL y TABI_SM360_TOKENS.
"""

import argparse
import json
import os
import sys
from datetime import date, datetime

from sqlalchemy import text

from tabi.agents import cobranzas
from tabi.agents.engine import run_collections
from tabi.agents.verifier import run_verifications
from tabi.ai.writer import writer_from_settings
from tabi.reports import weekly
from tabi.agents.metrics_client import MetricsClient, http_fetch
from tabi.config import get_settings
from tabi.db import make_engine, tenant_transaction, validate_tenant_id


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="tabi.cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("create-agent"); s.add_argument("--tenant", required=True); s.add_argument("--owner", required=True)
    s = sub.add_parser("run"); s.add_argument("--tenant", required=True)
    s.add_argument("--simulate-now", type=datetime.fromisoformat)
    s = sub.add_parser("verify", help="programa y ejecuta las verificaciones vencidas (docs/06)")
    s.add_argument("--tenant", required=True); s.add_argument("--simulate-now", type=datetime.fromisoformat)
    s = sub.add_parser("report", help="genera el informe semanal (docs/07); regenerar crea otra versión")
    s.add_argument("--tenant", required=True); s.add_argument("--period", type=date.fromisoformat,
                                                               help="cualquier día de la semana (lunes a domingo)")
    s.add_argument("--out", help="guarda el HTML en este archivo")
    s = sub.add_parser("add-scope", help="agrega un permiso a una llave de integración existente")
    s.add_argument("--key-id", required=True); s.add_argument("--scope", required=True, choices=["reports.read"])
    s = sub.add_parser("findings"); s.add_argument("--tenant", required=True)
    s = sub.add_parser("create-integration-key"); s.add_argument("--tenant", required=True)
    s.add_argument("--client", required=True, choices=["thinksflow", "connector", "admin"])
    s.add_argument("--scopes", required=True, help="separados por coma: tf.actions, admin")
    s = sub.add_parser("revoke-integration-key"); s.add_argument("--key-id", required=True)
    a = p.parse_args(argv)

    if a.cmd in ("create-integration-key", "revoke-integration-key", "add-scope"):
        _integration_key(a)
        return
    tenant = validate_tenant_id(a.tenant)

    if a.cmd == "create-agent":
        url = os.environ.get("TABI_ADMIN_DATABASE_URL") or sys.exit("Falta TABI_ADMIN_DATABASE_URL")
        with make_engine(url).begin() as conn:
            conn.execute(text("""
                INSERT INTO tabi.agent_instances (tenant_id, agent_code, agent_version, data_sources, rule_params,
                                                  human_owner_email, updated_by)
                VALUES (:t, :c, :v, ARRAY['sm360'], '{}', :o, 'cli')
                ON CONFLICT (tenant_id, agent_code) DO NOTHING
            """), {"t": tenant, "c": cobranzas.AGENT_CODE, "v": cobranzas.AGENT_VERSION, "o": a.owner})
            conn.execute(text("""
                INSERT INTO tabi.audit_log (tenant_id, actor, action, object_type, object_id, after)
                VALUES (:t, 'admin:cli', 'agent_instance.created', 'agent_instance', :c, CAST(:af AS jsonb))
            """), {"t": tenant, "c": cobranzas.AGENT_CODE, "af": json.dumps({"owner": a.owner})})
        print(f"agente {cobranzas.AGENT_CODE} {cobranzas.AGENT_VERSION} listo para {tenant}")
        return

    settings = get_settings()
    engine = make_engine(settings.database_url)
    if a.cmd == "run":
        if a.simulate_now and not tenant.startswith("demo-"):
            sys.exit("--simulate-now solo se permite en empresas demo-*")
        token = settings.sm360_token_map().get(tenant) or sys.exit(f"Sin token de SM360 para {tenant}")
        result = run_collections(engine, tenant, MetricsClient(http_fetch(settings.sm360_url, token)),
                                 trigger="manual", kill_switch=settings.kill_switch_on, now=a.simulate_now,
                                 writer=writer_from_settings(engine, tenant, settings))
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif a.cmd == "verify":
        if a.simulate_now and not tenant.startswith("demo-"):
            sys.exit("--simulate-now solo se permite en empresas demo-*")
        token = settings.sm360_token_map().get(tenant) or sys.exit(f"Sin token de SM360 para {tenant}")
        result = run_verifications(engine, tenant, MetricsClient(http_fetch(settings.sm360_url, token)),
                                   kill_switch=settings.kill_switch_on, now=a.simulate_now)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif a.cmd == "report":
        token = settings.sm360_token_map().get(tenant)
        metrics = MetricsClient(http_fetch(settings.sm360_url, token)) if token else None
        result = weekly.generate(engine, tenant, metrics, period_start=a.period,
                                 kill_switch=settings.kill_switch_on, actor="human:tabi-admin",
                                 writer=writer_from_settings(engine, tenant, settings))
        if a.out and result["status"] == "succeeded":
            with tenant_transaction(engine, tenant) as conn:
                body = conn.execute(text("SELECT html FROM tabi.reports WHERE report_id = :r"),
                                    {"r": result["report_id"]}).scalar_one()
            with open(a.out, "w", encoding="utf-8") as fh:
                fh.write(body)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif a.cmd == "findings":
        with tenant_transaction(engine, tenant) as conn:
            rows = conn.execute(text("""
                SELECT f.rule_id, f.entity_id, f.severity, f.status, round(f.priority_score) AS prioridad,
                       a.action_template, a.status AS action_status
                  FROM tabi.findings f LEFT JOIN tabi.actions a ON a.finding_id = f.finding_id
                 ORDER BY f.priority_score DESC NULLS LAST
            """)).all()
        for r in rows:
            print(" | ".join(str(x) for x in r))


def _integration_key(a) -> None:
    """Llaves HMAC de la API. El secreto se muestra UNA vez y se guarda cifrado con TABI_SECRETS_KEY."""
    from tabi.security import encrypt, new_integration_secret
    url = os.environ.get("TABI_ADMIN_DATABASE_URL") or sys.exit("Falta TABI_ADMIN_DATABASE_URL")
    with make_engine(url).begin() as conn:
        if a.cmd == "revoke-integration-key":
            row = conn.execute(text("UPDATE tabi.integration_keys SET status = 'revoked' WHERE key_id = :k "
                                    "RETURNING tenant_id"), {"k": a.key_id}).first()
            if row is None:
                sys.exit("llave no encontrada")
            tenant, after = row.tenant_id, {"key_id": a.key_id, "status": "revoked"}
            action = "integration_key.revoked"
        elif a.cmd == "add-scope":
            row = conn.execute(text("""
                UPDATE tabi.integration_keys SET scopes = ARRAY(SELECT DISTINCT unnest(scopes || ARRAY[:s]) ORDER BY 1)
                 WHERE key_id = :k AND status = 'active' RETURNING tenant_id, scopes
            """), {"k": a.key_id, "s": a.scope}).first()
            if row is None:
                sys.exit("llave activa no encontrada")
            tenant, after = row.tenant_id, {"key_id": a.key_id, "scopes": list(row.scopes)}
            action = "integration_key.scope_added"
        else:
            tenant = validate_tenant_id(a.tenant)
            scopes = sorted({x.strip() for x in a.scopes.split(",") if x.strip()})
            if not scopes or not set(scopes) <= {"tf.actions", "reports.read", "admin"}:
                sys.exit("scopes válidos: tf.actions, reports.read, admin")
            master = get_settings().secrets_key or sys.exit("Falta TABI_SECRETS_KEY")
            key_id, secret = new_integration_secret()
            conn.execute(text("""
                INSERT INTO tabi.integration_keys (key_id, tenant_id, client_system, scopes, secret_enc)
                VALUES (:k, :t, :c, :s, :e)
            """), {"k": key_id, "t": tenant, "c": a.client, "s": scopes, "e": encrypt(master, secret)})
            after = {"key_id": key_id, "client_system": a.client, "scopes": scopes}
            action = "integration_key.created"
        conn.execute(text("""
            INSERT INTO tabi.audit_log (tenant_id, actor, action, object_type, object_id, after)
            VALUES (:t, 'admin:cli', :ac, 'integration_key', :k, CAST(:af AS jsonb))
        """), {"t": tenant, "ac": action, "k": after["key_id"], "af": json.dumps(after)})
    if a.cmd == "create-integration-key":
        print(f"key_id: {key_id}")
        print("secreto (se muestra una sola vez; guárdelo en las Script Properties de TF):")
        print(secret)
    elif a.cmd == "add-scope":
        print(f"llave {a.key_id}: permisos {after['scopes']}")
    else:
        print(f"llave {a.key_id} revocada")


if __name__ == "__main__":
    main()
