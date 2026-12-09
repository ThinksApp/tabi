-- =====================================================================
-- Migración 0002: credenciales propias de SM360 Core e índices de métricas.
-- Se ejecuta como tabi_owner.
-- =====================================================================

-- Llaves del conector ERP (ingesta). Formato entregado al cliente: "<key_id>.<secreto>".
-- Solo se guarda SHA-256 del secreto (32 bytes aleatorios: no requiere estiramiento).
-- Sin RLS a propósito: se consulta antes de conocer el tenant (igual que tabi.integration_keys).
CREATE TABLE sm360.ingest_keys (
  key_id           text PRIMARY KEY CHECK (key_id ~ '^ik_[a-z0-9]{12}$'),
  tenant_id        text NOT NULL REFERENCES tabi.tenants,
  secret_sha256    char(64) NOT NULL,
  description      text NOT NULL,
  status           text NOT NULL DEFAULT 'active' CHECK (status IN ('active','revoked')),
  created_at       timestamptz NOT NULL DEFAULT now(),
  last_used_at     timestamptz
);

-- Tokens de consumidores de la Metrics API (p. ej. TABI). El token fija el tenant (contrato v1):
-- un consumidor que atiende varias empresas recibe un token por empresa. Sin RLS, por la misma razón.
CREATE TABLE sm360.service_tokens (
  token_id         text PRIMARY KEY CHECK (token_id ~ '^st_[a-z0-9]{12}$'),
  consumer         text NOT NULL,
  tenant_id        text NOT NULL REFERENCES tabi.tenants,
  secret_sha256    char(64) NOT NULL,
  status           text NOT NULL DEFAULT 'active' CHECK (status IN ('active','revoked')),
  created_at       timestamptz NOT NULL DEFAULT now(),
  last_used_at     timestamptz
);

-- Métricas: historial de un documento y fotos por fecha.
CREATE INDEX ar_snapshots_doc ON sm360.ar_snapshots (tenant_id, doc_type, doc_entry, snapshot_date);
CREATE INDEX ar_snapshots_customer ON sm360.ar_snapshots (tenant_id, snapshot_date, customer_code);
CREATE INDEX ar_documents_customer ON sm360.ar_documents (tenant_id, customer_code);

-- Privilegios
GRANT SELECT ON sm360.ingest_keys TO sm360_ingest;
GRANT UPDATE (last_used_at) ON sm360.ingest_keys TO sm360_ingest;
GRANT SELECT ON sm360.service_tokens TO sm360_reader;
GRANT UPDATE (last_used_at) ON sm360.service_tokens TO sm360_reader;
GRANT SELECT, INSERT, UPDATE, DELETE ON sm360.ingest_keys, sm360.service_tokens TO tabi_admin;
-- La foto de un día se puede rehacer (borrar y volver a tomar) por el proceso de ingesta.
GRANT DELETE ON sm360.ar_snapshots TO sm360_ingest;
