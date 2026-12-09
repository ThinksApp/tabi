-- =====================================================================
-- Migración 0003: definición del Agente de Cobranzas v1.0.0 (docs/02 §6.1).
-- Los parámetros son los valores por defecto; cada instancia puede ajustarlos
-- en agent_instances.rule_params (solo tabi_admin puede cambiarlos).
-- =====================================================================
INSERT INTO tabi.agent_definitions (agent_code, agent_version, purpose, business_process, rules, tools, action_templates)
VALUES ('COLLECTIONS', '1.0.0',
  'Detectar deuda vencida relevante, deterioro de pago y riesgo de cartera; proponer acciones internas de cobranza.',
  'COLLECTIONS',
  '{
     "COB-D":  {"max_age_hours": 36},
     "COB-R1": {"min_share_of_overdue": 0.01, "min_amount": 1000000},
     "COB-R2": {"ratio": 1.5, "min_docs": 3, "min_increase_days": 10, "window_days": 90},
     "COB-R3": {"max_overdue_pct": 30, "compare_days": 30},
     "bucket_weights": {"1-30": 1, "31-60": 2, "61-90": 3, ">90": 4},
     "recovery_rates": {"1-30": 0.9, "31-60": 0.7, "61-90": 0.5, ">90": 0.25},
     "recovery_rates_are_assumptions": true,
     "top_n_actions_per_run": 10,
     "recurrence_window_days": 90,
     "due_days_by_severity": {"LOW": 7, "MEDIUM": 5, "HIGH": 3, "CRITICAL": 2}
   }'::jsonb,
  ARRAY['sm360.collections.freshness', 'sm360.collections.open_items', 'sm360.collections.payment_behavior'],
  ARRAY['LLAMADA_SEGUIMIENTO', 'CORREO_RECORDATORIO_INTERNO', 'REVISAR_CONDICIONES_CREDITO',
        'ESCALAR_A_GERENCIA', 'PROPONER_CONVENIO']);
