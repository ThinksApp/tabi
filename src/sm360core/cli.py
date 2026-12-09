"""Administración de SM360 Core desde la línea de comandos (dentro del contenedor).

  python -m sm360core.cli create-tenant --tenant demo-cl --name "Empresa Demo"
  python -m sm360core.cli create-ingest-key --tenant demo-cl --description "Conector SAP B1"
  python -m sm360core.cli create-service-token --tenant demo-cl --consumer tabi
  python -m sm360core.cli seed-demo --tenant demo-cl [--as-of 2026-12-08] [--days 180] [--seed 42]
  python -m sm360core.cli snapshot --tenant demo-cl [--date 2026-12-08]

Las credenciales se muestran UNA sola vez; solo se guarda su hash.
Variables: SM360_ADMIN_DATABASE_URL (tabi_admin) para crear tenants y credenciales;
SM360_INGEST_DATABASE_URL (sm360_ingest) para cargar datos y tomar fotos.
"""

import argparse
import os
import sys
from datetime import date

from sqlalchemy import text

from sm360core import snapshot, synthetic
from sm360core.auth import new_credential, sha256_hex
from sm360core.db import make_engine, tenant_transaction, validate_tenant_id

DEMO_PREFIX = "demo-"


def _engine(var: str):
    url = os.environ.get(var)
    if not url:
        sys.exit(f"Falta la variable {var}")
    return make_engine(url)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="sm360core.cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("create-tenant"); s.add_argument("--tenant", required=True); s.add_argument("--name", required=True)
    s = sub.add_parser("create-ingest-key"); s.add_argument("--tenant", required=True); s.add_argument("--description", required=True)
    s = sub.add_parser("create-service-token"); s.add_argument("--tenant", required=True); s.add_argument("--consumer", required=True)
    s = sub.add_parser("seed-demo"); s.add_argument("--tenant", required=True)
    s.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    s.add_argument("--days", type=int, default=180); s.add_argument("--customers", type=int, default=40)
    s.add_argument("--seed", type=int, default=42)
    s = sub.add_parser("snapshot"); s.add_argument("--tenant", required=True)
    s.add_argument("--date", type=date.fromisoformat, default=date.today())
    a = p.parse_args(argv)
    tenant = validate_tenant_id(a.tenant)

    if a.cmd == "create-tenant":
        with _engine("SM360_ADMIN_DATABASE_URL").begin() as conn:
            conn.execute(text("INSERT INTO tabi.tenants (tenant_id, legal_name) VALUES (:t, :n) "
                              "ON CONFLICT (tenant_id) DO NOTHING"), {"t": tenant, "n": a.name})
        print(f"tenant {tenant} listo")
    elif a.cmd in ("create-ingest-key", "create-service-token"):
        ingest_key = a.cmd == "create-ingest-key"
        cred_id, credential = new_credential("ik_" if ingest_key else "st_")
        secret = credential.split(".", 1)[1]
        with _engine("SM360_ADMIN_DATABASE_URL").begin() as conn:
            if ingest_key:
                conn.execute(text("INSERT INTO sm360.ingest_keys (key_id, tenant_id, secret_sha256, description) "
                                  "VALUES (:i, :t, :h, :d)"),
                             {"i": cred_id, "t": tenant, "h": sha256_hex(secret), "d": a.description})
            else:
                conn.execute(text("INSERT INTO sm360.service_tokens (token_id, consumer, tenant_id, secret_sha256) "
                                  "VALUES (:i, :c, :t, :h)"),
                             {"i": cred_id, "c": a.consumer, "t": tenant, "h": sha256_hex(secret)})
        print("Credencial (se muestra una sola vez; guárdela en un lugar seguro):")
        print(credential)
    elif a.cmd == "seed-demo":
        if not tenant.startswith(DEMO_PREFIX):
            sys.exit(f"Por seguridad, los datos sintéticos solo se cargan en tenants '{DEMO_PREFIX}*'")
        data = synthetic.generate(a.as_of, a.days, a.customers, a.seed)
        with tenant_transaction(_engine("SM360_INGEST_DATABASE_URL"), tenant) as conn:
            print(synthetic.load(conn, data))
    elif a.cmd == "snapshot":
        with tenant_transaction(_engine("SM360_INGEST_DATABASE_URL"), tenant) as conn:
            print(f"foto {a.date}: {snapshot.take_snapshot(conn, a.date)} documentos abiertos")


if __name__ == "__main__":
    main()
