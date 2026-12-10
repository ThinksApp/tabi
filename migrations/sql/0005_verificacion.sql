-- =====================================================================
-- Migración 0005: motor de verificación (Fase 3a, docs/06-motor-verificacion.md).
-- =====================================================================
ALTER TABLE tabi.verifications
  ADD COLUMN rule_id         text,
  ADD COLUMN attempts        integer NOT NULL DEFAULT 0,
  ADD COLUMN last_attempt_on date,
  ADD COLUMN created_at      timestamptz NOT NULL DEFAULT now();
-- Una sola verificación pendiente por hallazgo (idempotencia de la programación).
CREATE UNIQUE INDEX verifications_one_pending ON tabi.verifications (finding_id) WHERE executed_at IS NULL;
CREATE INDEX verifications_due ON tabi.verifications (tenant_id, scheduled_for) WHERE executed_at IS NULL;
