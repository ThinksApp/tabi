"""Administración y operación manual de TABI (dentro del contenedor).

  python -m tabi.cli create-agent --tenant demo-cl --owner cobranzas@demo.invalid
  python -m tabi.cli run --tenant demo-cl [--simulate-now 2026-12-08T12:00:00+00:00]
  python -m tabi.cli findings --tenant demo-cl

--simulate-now solo se acepta en empresas demo-* (datos sintéticos congelados).
Variables: TABI_ADMIN_DATABASE_URL (create-agent), TABI_DATABASE_URL (rol runtime),
TABI_SM360_URL y TABI_SM360_TOKENS.
"""

import argparse
import json
import os
import sys
from datetime import datetime

from sqlalchemy import text

from tabi.agents import cobranzas
from tabi.agents.engine import run_collections
from tabi.agents.metrics_client import MetricsClient, http_fetch
from tabi.config import get_settings
from tabi.db import make_engine, tenant_transaction, validate_tenant_id


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="tabi.cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("create-agent"); s.add_argument("--tenant", required=True); s.add_argument("--owner", required=True)
    s = sub.add_parser("run"); s.add_argument("--tenant", required=True)
    s.add_argument("--simulate-now", type=datetime.fromisoformat)
    s = sub.add_parser("findings"); s.add_argument("--tenant", required=True)
    a = p.parse_args(argv)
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
                                 trigger="manual", kill_switch=settings.kill_switch_on, now=a.simulate_now)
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


if __name__ == "__main__":
    main()
