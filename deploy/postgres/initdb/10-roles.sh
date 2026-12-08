#!/bin/sh
# Se ejecuta automáticamente la primera vez que arranca el contenedor de PostgreSQL
# (docker-entrypoint-initdb.d). Crea los roles de aplicación con las contraseñas del .env.
set -eu
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -v owner_pw="$TABI_OWNER_PASSWORD" \
  -v runtime_pw="$TABI_RUNTIME_PASSWORD" \
  -v api_pw="$TABI_API_PASSWORD" \
  -v admin_pw="$TABI_ADMIN_PASSWORD" \
  -v ingest_pw="$SM360_INGEST_PASSWORD" \
  -v reader_pw="$SM360_READER_PASSWORD" <<'SQL'
SET tabi_bootstrap.owner_pw   = :'owner_pw';
SET tabi_bootstrap.runtime_pw = :'runtime_pw';
SET tabi_bootstrap.api_pw     = :'api_pw';
SET tabi_bootstrap.admin_pw   = :'admin_pw';
SET tabi_bootstrap.ingest_pw  = :'ingest_pw';
SET tabi_bootstrap.reader_pw  = :'reader_pw';
\i /tabi/db/bootstrap_roles.sql
SQL
