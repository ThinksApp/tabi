# TABI — Checkpoint del proyecto

**Última actualización:** 2026-12-08 · **Fase actual:** 1 aprobada; siguiente: Fase 2a (por iniciar, espera luz verde)

Este archivo permite que otra persona o IA retome el proyecto. Léelo primero.

## Qué es
ThinksApp Agentic Business Intelligence: una capa de agentes que conecta SmartMetrics360 (datos y KPIs) con ThinksFlow (gestión de acciones) para cerrar el ciclo dato → hallazgo → acción → verificación. El MVP es el Agente de Cobranzas.

## Reglas de trabajo (del brief del 2026-12-04)
- Una tarea a la vez; confirmar con Francisco antes de avanzar de fase.
- No modificar producción sin autorización expresa. No inventar tablas ni endpoints.
- No usar datos de ALO GROUP ni de clientes. El MVP usa datos sintéticos.
- La IA no calcula cifras; solo redacta sobre hechos calculados.

## Ubicaciones
| Qué | Dónde |
|---|---|
| Fuentes SM360 | `sources/SmartMetrics360` (clon de github.com/ThinksApp/SmartMetrics360, commit 16e98fe) |
| Fuentes ThinksFlow | `sources/ThinksFlow/*.txt` (exportación Apps Script, 99 archivos, 2026-12-04) |
| Respaldo SAP demo | `sources/Esquema Base de datos SmartMetrics360/SBODemoCL_final.bak` |
| Documentos | `tabi/docs/` |
| Contratos | `tabi/contracts/` (JSON Schema y OpenAPI) |
| Modelo de datos | `tabi/db/modelo-datos.v1.sql` (borrador, no es migración) |

## Estado de entregables (sección 17 del brief)
| # | Entregable | Estado |
|---|---|---|
| 1 | Diagnóstico técnico | ✓ `docs/01-diagnostico-tecnico.md` |
| 2 | Arquitectura de solución | ✓ borrador `docs/02-arquitectura-solucion.md` |
| 5 | Modelo de datos | ✓ borrador `db/modelo-datos.v1.sql` |
| 6 | Contratos API | ✓ borrador `contracts/` |
| 7 | Diagramas (componentes, secuencia, estados) | ✓ Mermaid dentro del doc 02 |
| 11 | Seguridad | Parcial (sección 8 del doc 02) |
| 16 | Costos | Preliminar (sección 10 del doc 02) |
| 17 | Roadmap | Preliminar (sección 11 del doc 02) |
| 19 | Registro de decisiones | ✓ `docs/03-registro-decisiones.md` |
| 20 | Checkpoint | ✓ este archivo |
| 3, 4, 8–10, 12–15, 18 | Requerimientos, código, scripts, infraestructura, pruebas, manuales, backlog | Pendientes (Fases 2–4) |

## Decisiones
- **Aceptadas (2026-12-08):** ADR-001 a ADR-009, todos. Ver `docs/03-registro-decisiones.md`.

## Hechos clave del diagnóstico
- La producción de SM360 está en cPanel + MySQL con datos congelados. El ETL, PostgreSQL y Superset ya no corren.
- `fact_cobranzas` no tiene historial ni `tenant_id` en la clave. Los endpoints `/ingest/*` usan sintaxis exclusiva de PostgreSQL.
- TF: Apps Script con una instalación por cliente, sin `doPost`, con `ID_PoI` obligatorio. Ya tiene la Bandeja de Acciones (AG-003), la hoja `AG_AccionesSeguimiento` con huella y el login SEC-001.
- TF está en migración a Python (según el PDF de infraestructura del 3-dic). El contrato de integración es independiente de esa migración.

## Pendientes de verificación [V]
- Precios vigentes de Vultr Santiago y disponibilidad de Object Storage en la región.
- Modelo, precio y retención de OpenAI para structured outputs.
- Vigencia y reglamento de la Ley 21.719; aplicabilidad de la Ley 21.663 (con abogado).
- Licencia de uso de SBODemoCL para demostraciones comerciales.

## Próximo paso
**Fase 2a**, pendiente de luz verde: crear el repo `ThinksApp/tabi` (privado), Docker Compose, el endurecimiento de la VM Vultr (la VM la crea Francisco: implica un gasto) y las migraciones con RLS y pruebas de aislamiento.
