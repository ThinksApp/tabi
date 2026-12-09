-- =====================================================================
-- Migración 0004: soporte de la API firmada para gestores de acciones (ThinksFlow).
-- =====================================================================
ALTER TABLE tabi.actions ADD COLUMN external_project_id text;
-- Feed de cambios por cursor (updated_at, action_id).
CREATE INDEX actions_feed ON tabi.actions (tenant_id, updated_at, action_id);
CREATE INDEX used_nonces_seen ON tabi.used_nonces (seen_at);
CREATE INDEX idempotency_created ON tabi.idempotency_records (created_at);

-- La API mueve el resultado del hallazgo al aprobar (OPEN -> IN_PROGRESS) y al ejecutarse la
-- acción (-> PENDING_VERIFICATION). Solo esa columna; nunca severidad, impacto ni cierre.
GRANT UPDATE (status) ON tabi.findings TO tabi_api;
-- Limpieza de registros vencidos (nonces > 10 min, idempotencia > 24 h).
GRANT DELETE ON tabi.idempotency_records TO tabi_api;
-- El worker toma ejecuciones encoladas por la API.
GRANT SELECT, UPDATE ON tabi.agent_runs TO tabi_runtime;
