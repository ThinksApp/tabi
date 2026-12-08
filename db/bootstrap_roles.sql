-- =====================================================================
-- TABI — Roles de base de datos (UNA vez por clúster, como superusuario,
-- conectado a la base de TABI).
--
-- SQL puro: las contraseñas llegan como parámetros de sesión, para que el
-- mismo archivo sirva desde psql (deploy/postgres/initdb/10-roles.sh) y desde
-- Python (tests/conftest.py):
--   SET tabi_bootstrap.owner_pw = '...';   runtime_pw, api_pw, admin_pw,
--   SET tabi_bootstrap.ingest_pw = '...';  reader_pw
--
-- Idempotente: si un rol existe, solo actualiza contraseña y atributos.
-- Ningún rol de aplicación es superusuario. Solo tabi_admin omite RLS
-- (operación humana de configuración multiempresa).
-- =====================================================================

DO $bootstrap$
DECLARE
  spec  record;
  pw    text;
BEGIN
  FOR spec IN
    SELECT * FROM (VALUES
      ('tabi_owner',   'owner_pw',   false),
      ('tabi_runtime', 'runtime_pw', false),
      ('tabi_api',     'api_pw',     false),
      ('tabi_admin',   'admin_pw',   true),
      ('sm360_ingest', 'ingest_pw',  false),
      ('sm360_reader', 'reader_pw',  false)
    ) AS s(role_name, setting, bypass_rls)
  LOOP
    pw := NULLIF(current_setting('tabi_bootstrap.' || spec.setting, true), '');
    IF pw IS NULL THEN
      RAISE EXCEPTION 'Falta la contraseña tabi_bootstrap.% para el rol %', spec.setting, spec.role_name;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = spec.role_name) THEN
      EXECUTE format('CREATE ROLE %I', spec.role_name);
    END IF;
    EXECUTE format(
      'ALTER ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION %s PASSWORD %L',
      spec.role_name, CASE WHEN spec.bypass_rls THEN 'BYPASSRLS' ELSE 'NOBYPASSRLS' END, pw);
  END LOOP;

  -- La base pertenece a tabi_owner; solo los roles de TABI pueden conectarse.
  EXECUTE format('ALTER DATABASE %I OWNER TO tabi_owner', current_database());
  EXECUTE format('REVOKE ALL ON DATABASE %I FROM PUBLIC', current_database());
  EXECUTE format(
    'GRANT CONNECT ON DATABASE %I TO tabi_runtime, tabi_api, tabi_admin, sm360_ingest, sm360_reader',
    current_database());
END
$bootstrap$;

-- En public solo crea objetos tabi_owner (tabla alembic_version de las migraciones).
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT CREATE ON SCHEMA public TO tabi_owner;
