#!/usr/bin/env bash
# Ejecuta las pruebas dentro de WSL Ubuntu contra el clúster de pruebas (~/tabi-pgtest, puerto 55432).
# Desde Windows (PowerShell):  wsl -d Ubuntu -- bash /mnt/c/Claude_Proyects_ThinksApp/tabi/scripts/pruebas_wsl.sh
# Requiere .env.test (no versionado) con TABI_TEST_PG_SUPERUSER_URL y el venv ~/tabi-venv.
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env.test; set +a
B=/usr/lib/postgresql/14/bin
D=$HOME/tabi-pgtest
"$B/pg_isready" -q -h localhost -p 55432 || \
  "$B/pg_ctl" -D "$D" -l "$D/server.log" -o "-p 55432 -c listen_addresses=localhost -k /tmp" -w start >/dev/null
"$HOME/tabi-venv/bin/python" -m pytest -p no:cacheprovider "$@"
