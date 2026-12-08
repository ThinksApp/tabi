-- =====================================================================
-- TABI — Migración 0001: esquema base, aislamiento por empresa (RLS),
-- privilegios por rol y auditoría encadenada.
-- Se ejecuta como tabi_owner (ver db/bootstrap_roles.sql).
-- Fuente de diseño: db/modelo-datos.v1.sql y docs/02-arquitectura-solucion.md §8.
-- =====================================================================

CREATE SCHEMA tabi;
CREATE SCHEMA sm360;

-- Tenant de la transacción en curso. NULL si no se fijó => RLS no devuelve filas.
CREATE FUNCTION tabi.current_tenant() RETURNS text
  LANGUAGE sql STABLE
  AS $$ SELECT NULLIF(current_setting('app.tenant_id', true), '') $$;

-- ---------------------------------------------------------------------
-- Común
-- ---------------------------------------------------------------------
CREATE TABLE tabi.tenants (
  tenant_id        text PRIMARY KEY CHECK (tenant_id ~ '^[a-z0-9-]{3,50}$'),
  legal_name       text NOT NULL,
  country          char(2) NOT NULL DEFAULT 'CL',
  currency         char(3) NOT NULL DEFAULT 'CLP',
  timezone         text NOT NULL DEFAULT 'America/Santiago',
  max_autonomy     smallint NOT NULL DEFAULT 2 CHECK (max_autonomy BETWEEN 1 AND 4),
  status           text NOT NULL DEFAULT 'active' CHECK (status IN ('active','suspended','offboarding')),
  data_retention   jsonb NOT NULL DEFAULT '{"evidence_months":24,"llm_prompts_days":90}',
  created_at       timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------
-- SM360
-- ---------------------------------------------------------------------
CREATE TABLE sm360.sync_runs (
  sync_run_id      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id        text NOT NULL REFERENCES tabi.tenants,
  source_system    text NOT NULL,
  dataset          text NOT NULL,
  started_at       timestamptz NOT NULL,
  finished_at      timestamptz,
  status           text NOT NULL CHECK (status IN ('running','ok','failed')),
  rows_received    integer,
  rows_rejected    integer,
  watermark        text,
  error            text
);
CREATE INDEX sync_runs_tenant_dataset ON sm360.sync_runs (tenant_id, dataset, started_at DESC);

CREATE TABLE sm360.customers (
  tenant_id        text NOT NULL REFERENCES tabi.tenants,
  customer_code    text NOT NULL,
  customer_name    text NOT NULL,
  tax_id           text,
  is_natural_person boolean,
  credit_limit     numeric(19,2),
  payment_terms_days integer,
  sales_person     text,
  updated_at       timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, customer_code)
);

CREATE TABLE sm360.ar_documents (
  tenant_id        text NOT NULL REFERENCES tabi.tenants,
  doc_entry        integer NOT NULL,
  doc_type         text NOT NULL CHECK (doc_type IN ('INVOICE','DOWN_PAYMENT','DEBIT_NOTE','CREDIT_NOTE')),
  doc_num          integer NOT NULL,
  customer_code    text NOT NULL,
  doc_date         date NOT NULL,
  due_date         date NOT NULL,
  total_amount     numeric(19,2) NOT NULL,
  paid_to_date     numeric(19,2) NOT NULL,
  open_amount      numeric(19,2) GENERATED ALWAYS AS (total_amount - paid_to_date) STORED,
  canceled         boolean NOT NULL DEFAULT false,
  source_create_date date,
  source_update_date date,
  sync_run_id      uuid REFERENCES sm360.sync_runs,
  PRIMARY KEY (tenant_id, doc_type, doc_entry)
);

CREATE TABLE sm360.ar_snapshots (
  tenant_id        text NOT NULL REFERENCES tabi.tenants,
  snapshot_date    date NOT NULL,
  doc_type         text NOT NULL,
  doc_entry        integer NOT NULL,
  customer_code    text NOT NULL,
  due_date         date NOT NULL,
  open_amount      numeric(19,2) NOT NULL,
  days_overdue     integer NOT NULL,
  bucket           text NOT NULL,
  PRIMARY KEY (tenant_id, snapshot_date, doc_type, doc_entry)
) PARTITION BY RANGE (snapshot_date);
-- Partición por defecto; las mensuales se crean en la Fase 2b. No recibe privilegios:
-- solo se accede a través de la tabla padre (que tiene RLS).
CREATE TABLE sm360.ar_snapshots_default PARTITION OF sm360.ar_snapshots DEFAULT;

-- ---------------------------------------------------------------------
-- TABI: agentes
-- ---------------------------------------------------------------------
CREATE TABLE tabi.agent_definitions (
  agent_code       text NOT NULL,
  agent_version    text NOT NULL CHECK (agent_version ~ '^\d+\.\d+\.\d+$'),
  purpose          text NOT NULL,
  business_process text NOT NULL,
  rules            jsonb NOT NULL,
  tools            text[] NOT NULL,
  action_templates text[] NOT NULL,
  PRIMARY KEY (agent_code, agent_version)
);

CREATE TABLE tabi.agent_instances (
  agent_instance_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id        text NOT NULL REFERENCES tabi.tenants,
  agent_code       text NOT NULL,
  agent_version    text NOT NULL,
  scope            jsonb NOT NULL DEFAULT '{}',
  data_sources     text[] NOT NULL,
  rule_params      jsonb NOT NULL,
  schedule_cron    text NOT NULL DEFAULT '0 7 * * *',
  autonomy_level   smallint NOT NULL DEFAULT 2 CHECK (autonomy_level BETWEEN 1 AND 4),
  allowed_auto_actions text[] NOT NULL DEFAULT '{}',
  ai_budget_usd_month numeric(10,2) NOT NULL DEFAULT 5 CHECK (ai_budget_usd_month >= 0),
  human_owner_email text NOT NULL,
  status           text NOT NULL DEFAULT 'active' CHECK (status IN ('active','suspended','disabled')),
  suspended_reason text,
  updated_at       timestamptz NOT NULL DEFAULT now(),
  updated_by       text NOT NULL,
  UNIQUE (tenant_id, agent_code),
  FOREIGN KEY (agent_code, agent_version) REFERENCES tabi.agent_definitions,
  CHECK (status <> 'suspended' OR suspended_reason IS NOT NULL)
);

CREATE TABLE tabi.agent_runs (
  run_id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id        text NOT NULL REFERENCES tabi.tenants,
  agent_instance_id uuid NOT NULL REFERENCES tabi.agent_instances,
  agent_version    text NOT NULL,
  trigger          text NOT NULL CHECK (trigger IN ('schedule','manual','event','retry')),
  status           text NOT NULL CHECK (status IN ('queued','running','succeeded','failed','skipped')),
  queued_at        timestamptz NOT NULL DEFAULT now(),
  started_at       timestamptz,
  finished_at      timestamptz,
  attempts         smallint NOT NULL DEFAULT 0,
  locked_until     timestamptz,
  data_as_of       timestamptz,
  findings_new     integer NOT NULL DEFAULT 0,
  findings_updated integer NOT NULL DEFAULT 0,
  actions_proposed integer NOT NULL DEFAULT 0,
  tokens_in        integer NOT NULL DEFAULT 0,
  tokens_out       integer NOT NULL DEFAULT 0,
  cost_usd         numeric(10,4) NOT NULL DEFAULT 0,
  skip_reason      text,
  error            text
);
CREATE UNIQUE INDEX agent_runs_one_active ON tabi.agent_runs (agent_instance_id)
  WHERE status IN ('queued','running');
CREATE INDEX agent_runs_queue ON tabi.agent_runs (status, queued_at) WHERE status = 'queued';

-- ---------------------------------------------------------------------
-- TABI: hallazgos
-- ---------------------------------------------------------------------
CREATE TABLE tabi.findings (
  finding_id       uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  finding_key      char(64) NOT NULL CHECK (finding_key ~ '^[a-f0-9]{64}$'),
  tenant_id        text NOT NULL REFERENCES tabi.tenants,
  agent_instance_id uuid NOT NULL REFERENCES tabi.agent_instances,
  rule_id          text NOT NULL,
  business_process text NOT NULL,
  entity_type      text NOT NULL,
  entity_id        text NOT NULL,
  indicator        text NOT NULL,
  severity         text NOT NULL CHECK (severity IN ('LOW','MEDIUM','HIGH','CRITICAL')),
  priority_score   numeric,
  status           text NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN','IN_PROGRESS','PENDING_VERIFICATION',
                     'RESOLVED','PARTIALLY_RESOLVED','PERSISTENT','NOT_VERIFIABLE','DISMISSED')),
  recurrence_of    uuid REFERENCES tabi.findings,
  resolution_criteria jsonb NOT NULL,
  impact_potential numeric(19,2),
  impact_estimated numeric(19,2),
  impact_verified  numeric(19,2),
  currency         char(3) NOT NULL,
  impact_method    text NOT NULL,
  current_payload  jsonb NOT NULL,
  first_detected_at timestamptz NOT NULL DEFAULT now(),
  last_observed_at timestamptz NOT NULL DEFAULT now(),
  closed_at        timestamptz,
  closed_by        text,
  close_reason     text,
  CHECK (status <> 'DISMISSED' OR close_reason IS NOT NULL)
);
-- Idempotencia: un solo hallazgo no cerrado por clave.
CREATE UNIQUE INDEX findings_open_key ON tabi.findings (tenant_id, finding_key)
  WHERE status NOT IN ('RESOLVED','DISMISSED','NOT_VERIFIABLE');
CREATE INDEX findings_tenant_status ON tabi.findings (tenant_id, status, severity);

CREATE TABLE tabi.finding_observations (
  observation_id   bigserial PRIMARY KEY,
  tenant_id        text NOT NULL REFERENCES tabi.tenants,
  finding_id       uuid NOT NULL REFERENCES tabi.findings,
  run_id           uuid NOT NULL REFERENCES tabi.agent_runs,
  data_as_of       timestamptz NOT NULL,
  observed_value   numeric,
  expected_value   numeric,
  deviation        numeric,
  severity         text NOT NULL,
  payload          jsonb NOT NULL,
  created_at       timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE tabi.evidence (
  evidence_id      text NOT NULL,
  tenant_id        text NOT NULL REFERENCES tabi.tenants,
  finding_id       uuid NOT NULL REFERENCES tabi.findings,
  run_id           uuid NOT NULL REFERENCES tabi.agent_runs,
  source           text NOT NULL,
  reference        text NOT NULL,
  as_of            timestamptz NOT NULL,
  "values"         jsonb NOT NULL,
  payload_sha256   char(64) NOT NULL,
  PRIMARY KEY (finding_id, evidence_id, run_id)
);

-- ---------------------------------------------------------------------
-- TABI: acciones, decisiones, verificación
-- ---------------------------------------------------------------------
CREATE TABLE tabi.actions (
  action_id        uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  action_key       char(64) NOT NULL CHECK (action_key ~ '^[a-f0-9]{64}$'),
  tenant_id        text NOT NULL REFERENCES tabi.tenants,
  finding_id       uuid NOT NULL REFERENCES tabi.findings,
  action_template  text NOT NULL,
  kind             text NOT NULL CHECK (kind IN ('TASK','ISSUE','RISK','ACTION_PLAN')),
  external_effect  boolean NOT NULL DEFAULT false,
  status           text NOT NULL DEFAULT 'PROPOSED' CHECK (status IN ('PROPOSED','APPROVED','REJECTED','DISPATCHED',
                     'PENDING','IN_PROGRESS','OVERDUE','EXECUTED','CANCELLED')),
  autonomy_level   smallint NOT NULL CHECK (autonomy_level BETWEEN 1 AND 4),
  requires_approval boolean NOT NULL,
  owner_email      text NOT NULL,
  due_date         date NOT NULL,
  payload          jsonb NOT NULL,
  external_system  text,
  external_task_id text,
  version          integer NOT NULL DEFAULT 1 CHECK (version >= 1),
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, action_key),
  -- Contacto con terceros => siempre aprobación humana (brief §7 y §9).
  CHECK (NOT external_effect OR requires_approval)
);
CREATE INDEX actions_outbox ON tabi.actions (tenant_id, updated_at, version);

CREATE TABLE tabi.action_events (
  event_id         bigserial PRIMARY KEY,
  tenant_id        text NOT NULL REFERENCES tabi.tenants,
  action_id        uuid NOT NULL REFERENCES tabi.actions,
  event_type       text NOT NULL,
  actor            text NOT NULL,
  occurred_at      timestamptz NOT NULL,
  data             jsonb NOT NULL DEFAULT '{}',
  idempotency_key  uuid,
  UNIQUE (tenant_id, idempotency_key)
);

CREATE TABLE tabi.approvals (
  approval_id      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id        text NOT NULL REFERENCES tabi.tenants,
  action_id        uuid NOT NULL UNIQUE REFERENCES tabi.actions,
  decision         text NOT NULL CHECK (decision IN ('APPROVE','REJECT','AUTO_APPROVE')),
  decided_by       text NOT NULL,
  reason           text,
  policy_ref       text,
  decided_at       timestamptz NOT NULL DEFAULT now(),
  CHECK (decision <> 'REJECT' OR reason IS NOT NULL),
  CHECK (decision <> 'AUTO_APPROVE' OR policy_ref IS NOT NULL)
);

CREATE TABLE tabi.verifications (
  verification_id  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id        text NOT NULL REFERENCES tabi.tenants,
  finding_id       uuid NOT NULL REFERENCES tabi.findings,
  scheduled_for    date NOT NULL,
  executed_at      timestamptz,
  data_as_of       timestamptz,
  baseline         numeric,
  observed         numeric,
  outcome          text CHECK (outcome IN ('RESOLVED','PARTIALLY_RESOLVED','PERSISTENT','NOT_VERIFIABLE')),
  verified_impact  numeric(19,2),
  detail           jsonb
);

-- ---------------------------------------------------------------------
-- TABI: integración, IA, eventos, auditoría
-- ---------------------------------------------------------------------
-- Sin RLS a propósito: la API busca la clave ANTES de conocer el tenant.
-- Solo tabi_api (lectura) y tabi_admin tienen privilegios.
CREATE TABLE tabi.integration_keys (
  key_id           text PRIMARY KEY,
  tenant_id        text NOT NULL REFERENCES tabi.tenants,
  client_system    text NOT NULL CHECK (client_system IN ('thinksflow','connector','admin')),
  scopes           text[] NOT NULL,
  secret_enc       bytea NOT NULL,
  status           text NOT NULL DEFAULT 'active' CHECK (status IN ('active','rotating','revoked')),
  created_at       timestamptz NOT NULL DEFAULT now(),
  expires_at       timestamptz
);

CREATE TABLE tabi.used_nonces (
  key_id           text NOT NULL REFERENCES tabi.integration_keys,
  nonce            text NOT NULL,
  seen_at          timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (key_id, nonce)
);

CREATE TABLE tabi.idempotency_records (
  tenant_id        text NOT NULL REFERENCES tabi.tenants,
  idempotency_key  uuid NOT NULL,
  request_hash     char(64) NOT NULL,
  response_status  smallint NOT NULL,
  response_body    jsonb NOT NULL,
  created_at       timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, idempotency_key)
);

CREATE TABLE tabi.domain_events (
  event_id         bigserial PRIMARY KEY,
  tenant_id        text NOT NULL REFERENCES tabi.tenants,
  event_type       text NOT NULL,
  aggregate_id     uuid NOT NULL,
  payload          jsonb NOT NULL,
  created_at       timestamptz NOT NULL DEFAULT now(),
  processed_at     timestamptz
);
CREATE INDEX domain_events_pending ON tabi.domain_events (event_id) WHERE processed_at IS NULL;

CREATE TABLE tabi.llm_calls (
  llm_call_id      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id        text NOT NULL REFERENCES tabi.tenants,
  run_id           uuid REFERENCES tabi.agent_runs,
  provider         text NOT NULL,
  model            text NOT NULL,
  purpose          text NOT NULL,
  tokens_in        integer NOT NULL,
  tokens_out       integer NOT NULL,
  cost_usd         numeric(10,6) NOT NULL,
  latency_ms       integer,
  outcome          text NOT NULL CHECK (outcome IN ('ok','schema_invalid','numbers_mismatch','error','budget_exceeded')),
  prompt_sha256    char(64),
  created_at       timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE tabi.audit_log (
  audit_id         bigserial PRIMARY KEY,
  tenant_id        text REFERENCES tabi.tenants,
  occurred_at      timestamptz NOT NULL DEFAULT now(),
  actor            text NOT NULL,
  action           text NOT NULL,
  object_type      text NOT NULL,
  object_id        text NOT NULL,
  before           jsonb,
  after            jsonb,
  correlation_id   uuid,
  prev_hash        char(64),
  row_hash         char(64) NOT NULL
);
CREATE INDEX audit_log_tenant ON tabi.audit_log (tenant_id, audit_id);

-- Encadenamiento por empresa: cada fila guarda el hash de la anterior del mismo tenant.
-- Los valores de prev_hash/row_hash que envíe el cliente se ignoran.
CREATE FUNCTION tabi.audit_log_chain() RETURNS trigger
  LANGUAGE plpgsql AS $$
DECLARE
  previous char(64);
BEGIN
  PERFORM pg_advisory_xact_lock(hashtext('tabi.audit_log:' || COALESCE(NEW.tenant_id, '')));
  SELECT a.row_hash INTO previous
    FROM tabi.audit_log a
   WHERE a.tenant_id IS NOT DISTINCT FROM NEW.tenant_id
   ORDER BY a.audit_id DESC
   LIMIT 1;
  NEW.prev_hash := previous;
  NEW.row_hash := encode(sha256(convert_to(concat_ws('|',
      COALESCE(previous, ''), COALESCE(NEW.tenant_id, ''), NEW.audit_id::text,
      to_char(NEW.occurred_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US'),
      NEW.actor, NEW.action, NEW.object_type, NEW.object_id,
      COALESCE(NEW.before::text, ''), COALESCE(NEW.after::text, ''),
      COALESCE(NEW.correlation_id::text, '')), 'UTF8')), 'hex');
  RETURN NEW;
END $$;

CREATE TRIGGER audit_log_chain BEFORE INSERT ON tabi.audit_log
  FOR EACH ROW EXECUTE FUNCTION tabi.audit_log_chain();

-- Solo inserción: ni siquiera el dueño puede modificar o borrar.
CREATE FUNCTION tabi.audit_log_immutable() RETURNS trigger
  LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'audit_log es de solo inserción (operación % bloqueada)', TG_OP
    USING ERRCODE = 'insufficient_privilege';
END $$;

CREATE TRIGGER audit_log_no_update_delete BEFORE UPDATE OR DELETE ON tabi.audit_log
  FOR EACH ROW EXECUTE FUNCTION tabi.audit_log_immutable();
CREATE TRIGGER audit_log_no_truncate BEFORE TRUNCATE ON tabi.audit_log
  FOR EACH STATEMENT EXECUTE FUNCTION tabi.audit_log_immutable();

-- ---------------------------------------------------------------------
-- Row Level Security: toda tabla con tenant_id, salvo integration_keys.
-- FORCE para que tampoco el dueño la omita.
-- ---------------------------------------------------------------------
DO $$
DECLARE
  t record;
BEGIN
  -- Tablas normales y padres particionados; las particiones se acceden solo vía el padre.
  FOR t IN
    SELECT n.nspname AS schema_name, c.relname AS table_name
      FROM pg_class c
      JOIN pg_namespace n ON n.oid = c.relnamespace
      JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'tenant_id' AND NOT a.attisdropped
     WHERE n.nspname IN ('tabi', 'sm360')
       AND c.relkind IN ('r', 'p')
       AND NOT c.relispartition
       AND (n.nspname, c.relname) <> ('tabi', 'integration_keys')
  LOOP
    EXECUTE format('ALTER TABLE %I.%I ENABLE ROW LEVEL SECURITY', t.schema_name, t.table_name);
    EXECUTE format('ALTER TABLE %I.%I FORCE ROW LEVEL SECURITY', t.schema_name, t.table_name);
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON %I.%I USING (tenant_id = tabi.current_tenant()) '
      'WITH CHECK (tenant_id = tabi.current_tenant())', t.schema_name, t.table_name);
  END LOOP;
END $$;

-- ---------------------------------------------------------------------
-- Privilegios (mínimo privilegio, docs/02 §8)
-- ---------------------------------------------------------------------
REVOKE ALL ON SCHEMA tabi, sm360 FROM PUBLIC;
REVOKE ALL ON FUNCTION tabi.current_tenant() FROM PUBLIC;

GRANT USAGE ON SCHEMA tabi TO tabi_runtime, tabi_api, tabi_admin, sm360_ingest, sm360_reader;
GRANT USAGE ON SCHEMA sm360 TO sm360_ingest, sm360_reader, tabi_admin;
GRANT EXECUTE ON FUNCTION tabi.current_tenant()
  TO tabi_runtime, tabi_api, tabi_admin, sm360_ingest, sm360_reader;

-- SM360
GRANT SELECT, INSERT, UPDATE ON sm360.sync_runs, sm360.customers, sm360.ar_documents TO sm360_ingest;
GRANT SELECT, INSERT ON sm360.ar_snapshots TO sm360_ingest;
GRANT SELECT ON sm360.sync_runs, sm360.customers, sm360.ar_documents, sm360.ar_snapshots TO sm360_reader;
GRANT SELECT ON tabi.tenants TO sm360_ingest, sm360_reader;

-- Runtime de agentes: NO puede modificar su configuración ni sus permisos.
GRANT SELECT ON tabi.tenants, tabi.agent_definitions, tabi.agent_instances TO tabi_runtime;
GRANT SELECT, INSERT, UPDATE ON tabi.agent_runs, tabi.findings, tabi.actions,
  tabi.verifications, tabi.domain_events TO tabi_runtime;
GRANT SELECT, INSERT ON tabi.finding_observations, tabi.evidence, tabi.llm_calls,
  tabi.approvals, tabi.action_events, tabi.audit_log TO tabi_runtime;

-- API: integración con gestores de acciones y operación.
GRANT SELECT ON tabi.tenants, tabi.agent_definitions, tabi.agent_instances, tabi.findings,
  tabi.finding_observations, tabi.evidence, tabi.agent_runs, tabi.verifications,
  tabi.llm_calls, tabi.integration_keys TO tabi_api;
GRANT SELECT, INSERT, UPDATE ON tabi.actions TO tabi_api;
GRANT SELECT, INSERT ON tabi.action_events, tabi.approvals, tabi.idempotency_records,
  tabi.audit_log, tabi.domain_events, tabi.agent_runs TO tabi_api;
GRANT SELECT, INSERT, DELETE ON tabi.used_nonces TO tabi_api;
-- Interruptor de suspensión: solo las columnas de estado, nunca autonomía ni permisos.
GRANT UPDATE (status, suspended_reason, updated_at, updated_by) ON tabi.agent_instances TO tabi_api;

-- Administración humana (BYPASSRLS): todo salvo modificar la auditoría.
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA tabi TO tabi_admin;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA sm360 TO tabi_admin;
REVOKE UPDATE, DELETE, TRUNCATE ON tabi.audit_log FROM tabi_admin;
REVOKE ALL ON sm360.ar_snapshots_default FROM tabi_admin;

GRANT USAGE ON ALL SEQUENCES IN SCHEMA tabi TO tabi_runtime, tabi_api, tabi_admin;
