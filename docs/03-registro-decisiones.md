# TABI — Registro de Decisiones de Arquitectura (ADR)

Formato: contexto · decisión · consecuencias. Estados: **Aceptado** (aprobado por ThinksApp) · **Propuesto** (espera aprobación) · **Reemplazado**.

---

## ADR-001 — Infraestructura del núcleo: Vultr Santiago
- **Estado:** Aceptado (2026-12-08, Francisco)
- **Contexto:** cPanel compartido no ejecuta procesos persistentes ni Docker. GCP se cerró el 2026-12-03.
- **Decisión:** una VM en Vultr Santiago con Docker Compose (PostgreSQL 16, SM360 Core, núcleo TABI y Caddy).
- **Consecuencias:** costo aproximado de USD 30–40 al mes; datos en Chile; portable a Azure o AWS si un cliente lo exige. Sin SLA corporativo. La demo pública de SM360 sigue en cPanel.

## ADR-002 — Diagnóstico como base y no asumir funcionalidades
- **Estado:** Aceptado
- **Decisión:** toda pieza de diseño se apoya en [01-diagnostico-tecnico.md](01-diagnostico-tecnico.md). Lo no verificado se marca **[V]** o **[P]**.

## ADR-003 — Framework de agentes propio y liviano
- **Estado:** Aceptado (2026-12-08, Francisco)
- **Contexto:** el MVP tiene un agente con un flujo fijo (consultar → reglas → redactar → registrar). Los frameworks (LangGraph, CrewAI, OpenAI Agents SDK) resuelven planificación dinámica y uso de herramientas por el LLM, y el MVP **prohíbe** ambas cosas por seguridad.
- **Decisión:** una clase base `Agent` con un ciclo `load_context → check_freshness → evaluate_rules → enrich_with_llm → upsert_findings → propose_actions`. La orquestación usa tablas de Postgres.
- **Consecuencias:** menos dependencias y costos predecibles, pero hay que escribir el programador y los reintentos (unas 300–500 líneas). Se reevalúa cuando haya agentes que deban coordinarse (Control de Gestión).

## ADR-004 — Integración TF por pull firmado (sin `doPost`)
- **Estado:** Aceptado (2026-12-08, Francisco)
- **Decisión:** TF consulta `GET /v1/tf/actions` cada 15 minutos y reporta decisiones, confirmaciones y eventos por POST saliente firmado con HMAC. TABI nunca llama a TF.
- **Consecuencias:** no se abre ninguna superficie de ataque en TF y el diseño sobrevive a la migración de TF a Python. Latencia de hasta 15 minutos.

## ADR-005 — Acciones sin proyecto: proyecto contenedor en el MVP
- **Estado:** Aceptado (2026-12-08, Francisco)
- **Contexto:** toda Tarea, Riesgo e Issue de TF exige `ID_PoI`.
- **Opciones:**
  - (a) Un proyecto "Acciones Empresariales" por instalación, con la hoja `TABI_Acciones` como registro.
  - (b) Volver opcional `ID_PoI` en TF.
  - (c) Módulo nuevo de acciones en TF.
- **Decisión propuesta:** (a) para el MVP. Reutiliza sin cambios el correo diario, los recordatorios, Mi Trabajo y los permisos. (c) queda en el backlog para cuando se valide el valor comercial.
- **Consecuencias:** en los reportes de portafolio aparece un "proyecto" que no lo es. Se filtra por `Tipo` del proyecto.

## ADR-006 — Aprobación humana en la Bandeja de TF
- **Estado:** Aceptado (2026-12-08, Francisco)
- **Decisión:** las acciones de nivel 2 aparecen en la Bandeja de Acciones de TF (patrón AG-003). El usuario las aprueba con su sesión SEC-001 y TF informa la decisión a TABI con la identidad del usuario.
- **Alternativa:** una consola web propia de TABI, que significaría un login y una interfaz más que mantener en el MVP.
- **Consecuencias:** sin TF no hay aprobación. Para vender TABI con otro gestor de acciones, la API de decisiones queda genérica.

## ADR-007 — Proveedor LLM: OpenAI tras una interfaz, con seudonimización
- **Estado:** Aceptado (2026-12-08, Francisco)
- **Decisión:** interfaz `LLMProvider` con implementación OpenAI (la cuenta ya existe), structured outputs, sin herramientas y con datos seudonimizados. Si el LLM falla o se agota el presupuesto, se usan plantillas determinísticas.
- **Consecuencias:** cambiar de proveedor significa una sola clase nueva. Antes de implementar, verificar el modelo, el precio y la política de retención vigentes.

## ADR-008 — Datos del MVP: generador sintético en formato SM360
- **Estado:** Aceptado (2026-12-08, Francisco)
- **Contexto:** restaurar `SBODemoCL` requiere SQL Server y Windows (costo de licencia y VM). Está prohibido usar datos de ALO GROUP o de clientes.
- **Decisión:** un generador sintético con semilla fija que produce documentos, pagos y 90 días de fotos, con casos plantados (cliente que se deteriora, cliente que paga tras la gestión, cliente que no paga). `SBODemoCL` queda solo para probar el conector más adelante.
- **Consecuencias:** las pruebas son reproducibles y no hay riesgo legal. La realidad del ERP se valida recién en el piloto.

## ADR-009 — Multiempresa con Row Level Security
- **Estado:** Aceptado (2026-12-08, Francisco)
- **Decisión:** una sola base con `tenant_id` y RLS en todos los esquemas `sm360` y `tabi`. El tenant se fija por transacción (`SET LOCAL app.tenant_id`).
- **Alternativa:** una base por cliente. Aísla más, pero cuesta más operarla. Se reserva para clientes que lo exijan por contrato.

## ADR-010 — SM360 Core como paquete separado dentro del repo TABI (MVP)
- **Estado:** Aceptado (2026-12-08, Francisco).
- **Contexto:** la Fase 2b necesita una capa de datos de SM360 multiempresa sobre PostgreSQL (esquema `sm360`, ya creado en la migración 0001). El repositorio SmartMetrics360 actual sirve la demo pública en cPanel con MySQL, y tocarlo arriesga producción. Además, sus despliegues los hace Francisco a mano.
- **Decisión:** el código nuevo de SM360 vive en `src/sm360core/`, un paquete y un servicio **independientes** de `src/tabi/`: no importan nada uno del otro y solo se hablan por el contrato `contracts/sm360-metrics-api.v1.yaml`. Tiene sus propios roles de base (`sm360_ingest`, `sm360_reader`) y sus propias credenciales (llaves de ingesta y tokens de servicio en el esquema `sm360`).
- **Consecuencias:** la demo de cPanel no se toca. Para vender SM360 por separado se mueve `src/sm360core/` y las migraciones del esquema `sm360` a su repositorio. El límite ya está trazado: es una operación de copiar, no de reescribir. Un riesgo: mientras convivan, alguien podría acoplar los paquetes. Una prueba automática verifica que no se importen entre sí.

## ADR-011 — Verificación conservadora: solo cuenta como cobro lo que SM360 confirma
- **Estado:** Aceptado (2026-12-10, Francisco). Diseño en `docs/06-motor-verificacion.md`.
- **Contexto:** el motor de verificación declara el **impacto verificado**, la cifra que se mostrará al cliente como valor de TABI. SM360 aún no distingue un pago de una nota de crédito (brecha B7).
- **Decisión:** el impacto verificado de COB-R1 suma solo los abonos parciales y los documentos cerrados como `PAID`. Las anulaciones y los cierres `UNKNOWN` no cuentan. Si esos montos bastan para cambiar el resultado, el hallazgo queda `NOT_VERIFIABLE` para revisión humana. COB-R2 y COB-R3 no declaran impacto en dinero.
- **Consecuencias:** el impacto declarado puede quedar por debajo del real hasta cerrar la brecha B7, pero nunca por encima. Se prefiere subestimar a perder credibilidad.
