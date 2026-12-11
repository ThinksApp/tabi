-- =====================================================================
-- Migración 0007: pasarela de IA (Fase 3c, docs/08). Solo un índice para sumar el gasto del mes.
-- =====================================================================
CREATE INDEX llm_calls_tenant_month ON tabi.llm_calls (tenant_id, created_at);
