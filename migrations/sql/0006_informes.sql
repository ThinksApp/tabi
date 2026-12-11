-- =====================================================================
-- Migración 0006: informe ejecutivo semanal (Fase 3b, docs/07-informe-ejecutivo.md).
-- =====================================================================
CREATE TABLE tabi.reports (
  report_id        uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id        text NOT NULL REFERENCES tabi.tenants,
  kind             text NOT NULL DEFAULT 'WEEKLY' CHECK (kind IN ('WEEKLY')),
  period_start     date NOT NULL,
  period_end       date NOT NULL CHECK (period_end >= period_start),
  version          integer NOT NULL CHECK (version >= 1),
  data_as_of       timestamptz,
  data_reliable    boolean NOT NULL,
  figures          jsonb NOT NULL,
  figures_sha256   char(64) NOT NULL CHECK (figures_sha256 ~ '^[a-f0-9]{64}$'),
  html             text NOT NULL,
  generated_by     text NOT NULL,
  generated_at     timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, kind, period_start, version)
);
CREATE INDEX reports_latest ON tabi.reports (tenant_id, kind, period_start DESC, version DESC);

ALTER TABLE tabi.reports ENABLE ROW LEVEL SECURITY;
ALTER TABLE tabi.reports FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON tabi.reports USING (tenant_id = tabi.current_tenant())
  WITH CHECK (tenant_id = tabi.current_tenant());

-- El worker genera; la API solo lee. Un informe no se modifica: regenerar crea otra versión.
GRANT SELECT, INSERT ON tabi.reports TO tabi_runtime;
GRANT SELECT ON tabi.reports TO tabi_api;
GRANT SELECT, INSERT, UPDATE, DELETE ON tabi.reports TO tabi_admin;
