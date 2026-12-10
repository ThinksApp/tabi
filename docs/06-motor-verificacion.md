# Motor de verificación (Fase 3a) — diseño

**Estado:** aprobado por Francisco (2026-12-10) e implementado (commit 4467f96, 125/125 pruebas). Desplegado el 2026-12-10 (migración 0005 aplicada, respaldo previo en B2). En la demo (`demo-cl`) el worker no verifica solo porque no tiene token de SM360 programado: el 23-12-2026 o después hay que ejecutar `verify` a mano, con un token de SM360 para `demo-cl` en `TABI_SM360_MANUAL_TOKENS`.

**Decisiones de implementación:**
- Una factura **anulada** sale de la línea base: no era deuda cobrable. No cuenta como cobro.
- En las empresas demo, que no se programan, la verificación se ejecuta a mano: `docker compose --profile tools run --rm tabi-admin verify --tenant demo-cl`.

## 1. Objetivo
Cerrar el ciclo: cuando la acción de un hallazgo se completa en ThinksFlow, el hallazgo queda `PENDING_VERIFICATION`. El motor comprueba **con datos de SM360**, después de un período de observación, si el problema realmente cambió, y deja el resultado con evidencia.

**Reglas que no se negocian:**
- Cálculo determinista, sin IA.
- Usa solo endpoints que ya existen en `contracts/sm360-metrics-api.v1.yaml` y en `src/sm360core/api.py`: `freshness`, `open-items`, `payment-behavior` y `documents/status`.
- Nunca escribe en SM360 ni en el ERP.
- Respeta el interruptor general (`TABI_KILL_SWITCH`) y el aislamiento por empresa (RLS).

## 2. Cuándo corre
1. **Programar:** el worker (cada pocos segundos, como `mark_overdue`) busca hallazgos `PENDING_VERIFICATION` sin verificación pendiente. Para cada uno crea una fila en `tabi.verifications` con `scheduled_for = fecha de paso a PENDING_VERIFICATION + período de observación`.
2. **Ejecutar:** una vez al día por empresa, después de la sincronización de SM360, ejecuta las verificaciones con `scheduled_for ≤ hoy` (hora de la empresa).
3. **Frescura:** si los datos de SM360 tienen más de 36 h (mismo umbral de `COB-D`), **no decide**. Reintenta al día siguiente y, después de 7 días sin datos frescos, el resultado es `NOT_VERIFIABLE`.

**Períodos de observación por defecto** (configurables por empresa en `rule_params`):

| Regla | Días | Por qué |
|---|---|---|
| COB-R1 deuda vencida de un cliente | 14 | Lo que dice la arquitectura (§5.3): da tiempo a que el pago llegue y se registre en el ERP |
| COB-R2 deterioro de pago | 30 | El promedio de atraso necesita nuevos pagos para moverse |
| COB-R3 cartera de la empresa | 30 | La comparación de tramos de la regla ya usa 30 días |
| COB-D datos no confiables | 1 | Basta con que la próxima sincronización llegue a tiempo |

## 3. Criterios por regla
Cada hallazgo ya guarda su línea base en `resolution_criteria` y su evidencia en `tabi.evidence`. El motor no vuelve a calcular la línea base.

### COB-R1 — deuda vencida de un cliente
- **Datos:** `GET /v1/collections/documents/status?as_of=hoy&doc_entries=…`, con los documentos de `resolution_criteria.documents`. El saldo inicial de cada documento sale de su evidencia (`open_amount`).
- **Recuperado** por documento = saldo inicial − saldo de hoy, contado **solo** si el documento sigue abierto (abono parcial) o se cerró como `PAID`.
- **No cuenta como recuperado:**
  - `CANCELLED`: la factura se anuló, no se cobró.
  - `UNKNOWN`: por ejemplo, una nota de crédito. Hoy SM360 no distingue esos cierres (brecha B7).
- **Porcentaje** = recuperado ÷ línea base (`baseline_overdue`).
- **Resultado:**
  - `RESOLVED` si el porcentaje es ≥ 80 %.
  - `PARTIALLY_RESOLVED` si es ≥ 30 %.
  - `PERSISTENT` si es menor.
- **`NOT_VERIFIABLE`:**
  - si algún documento ya no aparece (`found = false`);
  - si los montos `UNKNOWN` bastan para cambiar el resultado. Por ejemplo: con ellos llegaría al 80 % y sin ellos no. En ese caso un humano debe revisarlo.
- **Impacto verificado** = recuperado. Es el **único** impacto en dinero que TABI declara como verificado.

### COB-R2 — deterioro de pago
- **Datos:** `payment-behavior` del cliente, con la misma ventana del hallazgo.
- **Resultado:**
  - `RESOLVED` si el atraso promedio actual es ≤ al objetivo (`target_avg_days_late`).
  - `PARTIALLY_RESOLVED` si bajó al menos la mitad de la distancia entre la línea base y el objetivo.
  - `PERSISTENT` en otro caso.
  - `NOT_VERIFIABLE` si en la ventana hay menos documentos pagados que el mínimo de la regla.
- **Impacto verificado:** no aplica (vacío). Es un indicador de comportamiento, no dinero.

### COB-R3 — cartera vencida de la empresa
- **Datos:** `open-items` (totales) a hoy.
- **Dos condiciones:**
  - el porcentaje vencido es ≤ al umbral;
  - el tramo de más de 60 días es ≤ a la línea base (`baseline_over60`).
- **Resultado:**
  - `RESOLVED` si se cumplen ambas.
  - `PARTIALLY_RESOLVED` si se cumple una.
  - `PERSISTENT` si no se cumple ninguna.
- **Impacto verificado:** no aplica, para no contar dos veces lo que ya cuentan los hallazgos COB-R1 de cada cliente.

### COB-D — datos no confiables
- `RESOLVED` si la frescura vuelve a estar dentro del umbral. En otro caso, `PERSISTENT`.

## 4. Qué cambia en el hallazgo
| Resultado | Estado del hallazgo | Cierre | Qué sigue |
|---|---|---|---|
| `RESOLVED` | `RESOLVED` | `closed_at`, `closed_by = system:verifier` | Si reaparece dentro de 90 días, se crea uno nuevo marcado como recurrente (ya implementado) |
| `PARTIALLY_RESOLVED` | `PARTIALLY_RESOLVED` | sigue abierto | El agente puede proponer **una acción nueva** (ciclo 2) |
| `PERSISTENT` | `PERSISTENT` | sigue abierto | Igual: acción nueva en el siguiente ciclo |
| `NOT_VERIFIABLE` | `NOT_VERIFIABLE` | `closed_at`, motivo en `close_reason` | Queda para revisión humana en el informe ejecutivo |

**Ajuste necesario en el agente:** hoy propone una acción solo si el hallazgo **nunca** tuvo una. El ciclo pasaría a ser 1 + el número de verificaciones con resultado `PARTIALLY_RESOLVED` o `PERSISTENT`, y se usaría en `action_key(finding_id, plantilla, ciclo)`, que ya acepta ese parámetro. Así, cada ciclo tiene a lo sumo una acción y no se duplican.

**Registro de cada verificación:**
- La fila de `tabi.verifications` guarda la línea base, el valor observado, el resultado, el impacto verificado y el detalle por documento (`detail`).
- Además se escribe un `finding.verified` en `domain_events` y en `audit_log`, con actor `system:verifier`.

## 5. Cambios técnicos
- **Migración 0005:**
  - un índice único parcial para que haya **una sola verificación pendiente por hallazgo**: `(finding_id) WHERE executed_at IS NULL`;
  - una columna `attempts` para los reintentos por frescura.
  - `tabi_runtime` ya tiene permisos sobre `tabi.verifications`.
- **Código:**
  - `src/tabi/agents/verifier.py`: reglas puras (sin base de datos) más la orquestación;
  - una llamada desde `worker/main.py`;
  - un método `documents_status` en `metrics_client.py`.
- **Ajuste en `engine.py`:** el ciclo de acciones descrito en §4.
- **Fecha de paso a verificación:** se toma del evento de la acción que la dejó `EXECUTED` (`action_events`). No hace falta una columna nueva.

## 6. Pruebas previstas
- **Reglas puras, una por cada resultado de cada regla**, incluidos estos casos límite:
  - anulación y nota de crédito no cuentan como cobro;
  - `UNKNOWN` decisivo → `NOT_VERIFIABLE`;
  - documento no encontrado.
- **Integración:**
  - la verificación se programa al llegar `Completada` desde ThinksFlow;
  - no se ejecuta antes de su fecha;
  - con datos viejos reintenta y al 7.º día da `NOT_VERIFIABLE`;
  - es idempotente: correr dos veces no duplica;
  - una empresa no ve ni verifica hallazgos de otra;
  - el interruptor general la detiene;
  - `PERSISTENT` genera **una** acción nueva de ciclo 2.
- **En la demo (datos sintéticos):**
  - la acción ya completada (`TAR-000001`, Distribuidora Peumo Ltda.) se verificará sola el día 14;
  - para no esperar, se probará con una fecha simulada en las pruebas automáticas, sin tocar la base del servidor.

## 7. Fuera de alcance (Fase 3a)
- Informe ejecutivo (Fase 3b) y pasarela de IA (Fase 3c).
- Distinguir notas de crédito de pagos. Requiere extraer pagos y notas de crédito del ERP (brecha B7). Hasta entonces, esos cierres quedan como `UNKNOWN` y no cuentan como cobro.
