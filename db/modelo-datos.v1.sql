-- =====================================================================
-- TABI — Modelo de datos v1 (BORRADOR DE DISEÑO, Fase 1)
-- PostgreSQL 16. No es una migración: en la Fase 2 se convierte a Alembic.
-- Todas las tablas de negocio llevan tenant_id + Row Level Security.
-- =====================================================================

CREATE SCHEMA IF NOT EXISTS sm360;
CREATE SCHEMA IF NOT EXISTS tabi;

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
-- SM360 (evolución del repositorio SmartMetrics360)
-- ---------------------------------------------------------------------
CREATE TABLE sm360.sync_runs (                      -- frescura y trazabilidad de la ingesta
  sync_run_id      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id        text NOT NULL REFERENCES tabi.tenants,
  source_system    text NOT NULL,                   -- SAP_B1_MSSQL | SAP_B1_HANA | CSV | ...
  dataset          text NOT NULL,                   -- ar_documents | customers | ...
  started_at       timestamptz NOT NULL,
  finished_at      timestamptz,
  status           text NOT NULL CHECK (status IN ('running','ok','failed')),
  rows_received    integer,
  rows_rejected    integer,
  watermark        text,
  error            text
);

CREATE TABLE sm360.customers (
  tenant_id        text NOT NULL REFERENCES tabi.tenants,
  customer_code    text NOT NULL,                   -- OCRD.CardCode
  customer_name    text NOT NULL,
  tax_id           text,                            -- RUT: dato personal si es persona natural
  is_natural_person boolean,
  credit_limit     numeric(19,2),
  payment_terms_days integer,
  sales_person     text,
  updated_at       timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, customer_code)
);

CREATE TABLE sm360.ar_documents (                   -- estado actual (upsert desde el conector)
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

CREATE TABLE sm360.ar_snapshots (                   -- foto diaria: cierra la brecha B2 (verificación)
  tenant_id        text NOT NULL REFERENCES tabi.tenants,
  snapshot_date    date NOT NULL,
  doc_type         text NOT NULL,
  doc_entry        integer NOT NULL,
  customer_code    text NOT NULL,
  due_date         date NOT NULL,
  open_amount      numeric(19,2) NOT NULL,
  days_overdue     integer NOT NULL,
  bucket           text NOT NULL,                   -- mismas reglas que riesgo_por_dias
  PRIMARY KEY (tenant_id, snapshot_date, doc_type, doc_entry)
) PARTITION BY RANGE (snapshot_date);

-- ---------------------------------------------------------------------
-- TABI: agentes
-- ---------------------------------------------------------------------
CREATE TABLE tabi.agent_definitions (               -- catálogo global (código versionado)
  agent_code       text NOT NULL,                   -- COLLECTIONS, FINANCE, PMO...
  agent_version    text NOT NULL,
  purpose          text NOT NULL,
  business_process text NOT NULL,
  rules            jsonb NOT NULL,                  -- reglas disponibles y parámetros por defecto
  tools            text[] NOT NULL,                 -- capacidades permitidas (p. ej. sm360.collections.read)
  action_templates text[] NOT NULL,
  PRIMARY KEY (agent_code, agent_version)
);

CREATE TABLE tabi.agent_instances (                 -- agente habilitado para un tenant
  agent_instance_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id        text NOT NULL REFERENCES tabi.tenants,
  agent_code       text NOT NULL,
  agent_version    text NOT NULL,
  scope            jsonb NOT NULL DEFAULT '{}',     -- unidades de negocio, sociedades
  data_sources     text[] NOT NULL,
  rule_params      jsonb NOT NULL,                  -- umbrales del tenant
  schedule_cron    text NOT NULL DEFAULT '0 7 * * *',
  autonomy_level   smallint NOT NULL DEFAULT 2 CHECK (autonomy_level BETWEEN 1 AND 4),
  allowed_auto_actions text[] NOT NULL DEFAULT '{}',
  ai_budget_usd_month numeric(10,2) NOT NULL DEFAULT 5,
  human_owner_email text NOT NULL,
  status           text NOT NULL DEFAULT 'active' CHECK (status IN ('active','suspended','disabled')),
  suspended_reason text,
  updated_at       timestamptz NOT NULL DEFAULT now(),
  updated_by       text NOT NULL,
  UNIQUE (tenant_id, agent_code),
  FOREIGN KEY (agent_code, agent_version) REFERENCES tabi.agent_definitions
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
  locked_until     timestamptz,                     -- cola: SELECT ... FOR UPDATE SKIP LOCKED
  data_as_of       timestamptz,
  findings_new     integer DEFAULT 0,
  findings_updated integer DEFAULT 0,
  actions_proposed integer DEFAULT 0,
  tokens_in        integer DEFAULT 0,
  tokens_out       integer DEFAULT 0,
  cost_usd         numeric(10,4) DEFAULT 0,
  skip_reason      text,                            -- suspended | budget | stale_data | duplicate
  error            text
);
-- Un solo run activo por agente: evita análisis duplicados
CREATE UNIQUE INDEX one_active_run ON tabi.agent_runs (agent_instance_id)
  WHERE status IN ('queued','running');

-- ---------------------------------------------------------------------
-- TABI: hallazgos
-- ---------------------------------------------------------------------
CREATE TABLE tabi.findings (
  finding_id       uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  finding_key      char(64) NOT NULL,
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
  current_payload  jsonb NOT NULL,                  -- última versión completa (finding.v1)
  first_detected_at timestamptz NOT NULL DEFAULT now(),
  last_observed_at timestamptz NOT NULL DEFAULT now(),
  closed_at        timestamptz,
  closed_by        text,                            -- 'verification' | email
  close_reason     text
);
-- Idempotencia: un único hallazgo NO cerrado por clave
CREATE UNIQUE INDEX findings_open_key ON tabi.findings (tenant_id, finding_key)
  WHERE status NOT IN ('RESOLVED','DISMISSED','NOT_VERIFIABLE');

CREATE TABLE tabi.finding_observations (            -- historial por ejecución
  observation_id   bigserial PRIMARY KEY,
  tenant_id        text NOT NULL,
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
  tenant_id        text NOT NULL,
  finding_id       uuid NOT NULL REFERENCES tabi.findings,
  run_id           uuid NOT NULL REFERENCES tabi.agent_runs,
  source           text NOT NULL,
  reference        text NOT NULL,
  as_of            timestamptz NOT NULL,
  values           jsonb NOT NULL,
  payload_sha256   char(64) NOT NULL,
  PRIMARY KEY (finding_id, evidence_id, run_id)
);

-- ---------------------------------------------------------------------
-- TABI: acciones, decisiones, verificación
-- ---------------------------------------------------------------------
CREATE TABLE tabi.actions (
  action_id        uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  action_key       char(64) NOT NULL,
  tenant_id        text NOT NULL REFERENCES tabi.tenants,
  finding_id       uuid NOT NULL REFERENCES tabi.findings,
  action_template  text NOT NULL,
  kind             text NOT NULL,
  external_effect  boolean NOT NULL DEFAULT false,
  status           text NOT NULL DEFAULT 'PROPOSED',
  autonomy_level   smallint NOT NULL,
  requires_approval boolean NOT NULL,
  owner_email      text NOT NULL,
  due_date         date NOT NULL,
  payload          jsonb NOT NULL,                  -- action.v1
  external_system  text,
  external_task_id text,
  version          integer NOT NULL DEFAULT 1,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, action_key),
  CHECK (NOT external_effect OR requires_approval)  -- contacto externo => aprobación humana
);

CREATE TABLE tabi.action_events (
  event_id         bigserial PRIMARY KEY,
  tenant_id        text NOT NULL,
  action_id        uuid NOT NULL REFERENCES tabi.actions,
  event_type       text NOT NULL,
  actor            text NOT NULL,                   -- email, 'agent:<id>' o 'system'
  occurred_at      timestamptz NOT NULL,
  data             jsonb NOT NULL DEFAULT '{}',
  idempotency_key  uuid,
  UNIQUE (tenant_id, idempotency_key)
);

CREATE TABLE tabi.approvals (
  approval_id      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id        text NOT NULL,
  action_id        uuid NOT NULL REFERENCES tabi.actions UNIQUE,
  decision         text NOT NULL CHECK (decision IN ('APPROVE','REJECT','AUTO_APPROVE')),
  decided_by       text NOT NULL,
  reason           text,
  policy_ref       text,                            -- regla que autorizó un AUTO_APPROVE (nivel 3)
  decided_at       timestamptz NOT NULL DEFAULT now(),
  CHECK (decision <> 'REJECT' OR reason IS NOT NULL)
);

CREATE TABLE tabi.verifications (
  verification_id  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id        text NOT NULL,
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
-- TABI: integración, IA, auditoría
-- ---------------------------------------------------------------------
CREATE TABLE tabi.integration_keys (
  key_id           text PRIMARY KEY,
  tenant_id        text NOT NULL REFERENCES tabi.tenants,
  client_system    text NOT NULL,                   -- thinksflow | connector | admin
  scopes           text[] NOT NULL,
  secret_enc       bytea NOT NULL,                  -- Fernet; necesario para verificar HMAC
  status           text NOT NULL DEFAULT 'active' CHECK (status IN ('active','rotating','revoked')),
  created_at       timestamptz NOT NULL DEFAULT now(),
  expires_at       timestamptz
);

CREATE TABLE tabi.used_nonces (
  key_id           text NOT NULL,
  nonce            text NOT NULL,
  seen_at          timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (key_id, nonce)
);

CREATE TABLE tabi.idempotency_records (
  tenant_id        text NOT NULL,
  idempotency_key  uuid NOT NULL,
  request_hash     char(64) NOT NULL,
  response_status  smallint NOT NULL,
  response_body    jsonb NOT NULL,
  created_at       timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, idempotency_key)
);

CREATE TABLE tabi.domain_events (                   -- outbox interno
  event_id         bigserial PRIMARY KEY,
  tenant_id        text NOT NULL,
  event_type       text NOT NULL,                   -- finding.detected, action.approved, ...
  aggregate_id     uuid NOT NULL,
  payload          jsonb NOT NULL,
  created_at       timestamptz NOT NULL DEFAULT now(),
  processed_at     timestamptz
);

CREATE TABLE tabi.llm_calls (
  llm_call_id      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id        text NOT NULL,
  run_id           uuid REFERENCES tabi.agent_runs,
  provider         text NOT NULL,
  model            text NOT NULL,
  purpose          text NOT NULL,
  tokens_in        integer NOT NULL,
  tokens_out       integer NOT NULL,
  cost_usd         numeric(10,6) NOT NULL,
  latency_ms       integer,
  outcome          text NOT NULL CHECK (outcome IN ('ok','schema_invalid','numbers_mismatch','error','budget_exceeded')),
  prompt_sha256    char(64),                        -- el prompt completo solo si la retención lo permite
  created_at       timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE tabi.audit_log (                       -- solo inserción, encadenado
  audit_id         bigserial PRIMARY KEY,
  tenant_id        text,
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

-- ---------------------------------------------------------------------
-- Row Level Security (patrón; se aplica a TODAS las tablas con tenant_id)
-- ---------------------------------------------------------------------
-- ALTER TABLE tabi.findings ENABLE ROW LEVEL SECURITY;
-- ALTER TABLE tabi.findings FORCE ROW LEVEL SECURITY;
-- CREATE POLICY tenant_isolation ON tabi.findings
--   USING (tenant_id = current_setting('app.tenant_id', true))
--   WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
--
-- Roles (ninguno superusuario ni dueño de las tablas):
--   sm360_ingest  : INSERT/UPDATE en sm360.ar_documents, customers, sync_runs
--   sm360_reader  : SELECT en sm360.* (lo usa la Metrics API)
--   tabi_runtime  : SELECT/INSERT/UPDATE en findings, observations, evidence, actions, runs, llm_calls;
--                   SOLO SELECT en agent_instances (no puede ampliar sus permisos)
--   tabi_api      : acciones, decisiones, eventos, idempotency, nonces
--   tabi_admin    : configuración de agentes y tenants (operación humana)
--   audit_log     : INSERT para todos; UPDATE/DELETE revocados a todos
