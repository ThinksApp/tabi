# TABI — Checkpoint del proyecto

**Última actualización:** 2026-12-11 · **Fase actual:** 2d CERRADA (2026-12-09): TABI ↔ ThinksFlow de prueba funcionando de punta a punta (ver docs/05 §4). Respaldo diario cifrado a Backblaze B2 activo y probado (2026-12-10, docs/04). Fase 3a (motor de verificación): aprobada e implementada (docs/06, ADR-011, 125/125 pruebas); desplegada el 2026-12-10 (migración 0005). Verificar a mano demo-cl desde el 23-12-2026 (`tabi-admin verify --tenant demo-cl`). Fase 3b (informe ejecutivo): aprobada (opción A: ThinksFlow) e implementada (docs/07, 133/133 pruebas, adaptador TF v0.2.0); desplegada el 2026-12-11 (migración 0006, reports.read en tk_8mny5ikdd5i0, primer informe demo-cl generado). Probada desde TF de prueba el 2026-12-11 (hoja TABI_Informe OK, huella coincide): Fase 3b CERRADA. Fase 3c (pasarela IA): aprobada (gpt-6.1-terra, tope USD 10/mes) e implementada (docs/08, 151/151 pruebas con proveedor simulado); desplegada el 2026-12-11 con IA apagada (migración 0007); llave cargada solo en el worker y prueba real OK (informe demo v3 redactado por gpt-6.1-terra, USD 0,0016, cifras validadas). IA sigue apagada por defecto; encenderla requiere autorización. Siguiente: Fase 3 (gateway IA, informe ejecutivo) y propuesta COB-R4

### Instalación ThinksFlow de prueba (2026-12-09)
- Cuenta Google exclusiva de pruebas: `thinksapp.tabi.pruebas@gmail.com` (creada por Francisco; contraseña solo él). Sin datos de clientes.
- Planilla "ThinksFlow PRUEBA TABI" `1fvOy2WOva0wRfRUOFzVrrIJ1LpvDEdb7n1yTkaERATk`; proyecto Apps Script `1661dQ0KVYyROmhOV_mf8p4emY48yE49DDT_ULGA7rZiQAzRftLKB0f3j`.
- Aplicación web (implementación @2): `https://script.google.com/macros/s/AKfycbxArqsvufrbV2qmNVoL1OPQqHRIbQaDfVQCvH56GlLGsmGPnio-hjDSE1m6WeVrQ8hoTA/exec` (TF_WEB_APP_URL guardada).
- Creada con ENT-001: estructura exportada (solo encabezados, 18 hojas, revisada) desde la instalación `1tfuB8G0…` de Francisco con su autorización; `entornoInicializar()` en la planilla nueva.
- Código local en `C:\Claude_Proyects_ThinksApp\tf-prueba\src` (99 archivos del volcado 2026-12-04 + `tabiConfiguracion.gs`). Se sube con `clasp --user tabi push --force` (perfil `tabi`; el perfil por defecto de clasp es la cuenta de ALO GROUP y NO se usa).
- Ejecutar funciones: las ejecuta Francisco desde el editor (clasp no puede ejecutar ni fijar propiedades sin proyecto GCP).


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
Actualizado el 2026-12-11.

| # | Entregable | Estado |
|---|---|---|
| 1 | Diagnóstico técnico | ✓ `docs/01-diagnostico-tecnico.md` |
| 2 | Arquitectura de solución | ✓ `docs/02-arquitectura-solucion.md` |
| 3 | Requerimientos | Parcial: dentro de docs 02 y 05–08; falta consolidarlos (Fase 4) |
| 5 | Modelo de datos | ✓ migraciones 0001–0007 (`migrations/sql/`) |
| 6 | Contratos API | ✓ `contracts/` (acciones v1, API TF con informe) |
| 7 | Diagramas | ✓ Mermaid en el doc 02 |
| 8, 9, 10 | Código, migraciones, infraestructura | ✓ API, worker, agente de cobranzas, verificación, informe, pasarela de IA; VM en producción con HTTPS y respaldo cifrado diario |
| 11 | Seguridad | Parcial: diseño (doc 02 §8) y controles implementados; falta la verificación formal (P3 del doc 09) |
| 12 | Pruebas | 151 automáticas en verde; plan formal en `docs/09-plan-pruebas.md` (propuesto) |
| 13–15 | Scripts y manuales | Parcial: despliegue y respaldo documentados en doc 04; faltan los manuales de operación y uso (P8) |
| 16 | Costos | Preliminar (doc 02 §10); medición real en P7 |
| 17 | Roadmap | ✓ doc 02 §11; siguiente: Fase 4 |
| 18 | Backlog | Pendiente (Fase 4) |
| 19 | Registro de decisiones | ✓ `docs/03-registro-decisiones.md` (ADR-001 a ADR-011) |
| 20 | Checkpoint | ✓ este archivo |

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

## Fase 2a — hecho (2026-12-08)
- Repo: github.com/ThinksApp/tabi (privado), rama `main`; copia local en `tabi/`.
- `db/bootstrap_roles.sql`: 6 roles sin superusuario; solo `tabi_admin` omite RLS.
- `migrations/sql/0001_base.sql`: todas las tablas del modelo, RLS forzado en toda tabla con `tenant_id` (excepto `integration_keys`, a propósito), privilegios mínimos y `audit_log` encadenada y de solo inserción.
- `src/tabi/db.py`: `tenant_transaction()` fija el tenant solo durante la transacción.
- Pruebas: `scripts/pruebas_wsl.sh` (WSL Ubuntu, PostgreSQL 14 de prueba en `~/tabi-pgtest:55432`, venv `~/tabi-venv`, credenciales en `.env.test`, que no se versiona). Windows no alcanza la red de WSL, por eso las pruebas corren dentro de WSL.
- Docker Compose y Caddy escritos, pero **no probados** (no hay Docker usable en este equipo). Se prueban en la VM.

## Servidor de producción (2026-12-08)
VM `tabi-prod-01` en Vultr Santiago (64.176.30.94), plan vhf-2c-2gb (≈ USD 22/mes con respaldos diarios). Endurecida y con Docker; db, api y worker activos; Caddy detenido. 35/35 pruebas en verde con PostgreSQL 16. Detalle y operación: `docs/04-servidor-produccion.md`.

## Próximo paso
**DESARROLLO EN PAUSA desde el 2026-12-11**, por decisión de Francisco: el foco pasa a un diagnóstico comercial de ThinksApp (0 ventas de ThinksFlow, SM360 y Control Pyme). Los productos ya no apuntan solo a empresas con SAP B1; para TABI, evaluar una entrada genérica (Excel de cuentas por cobrar) cuando se retome. La VM y el respaldo diario siguen funcionando; la IA sigue apagada.

1. ~~DNS y HTTPS~~, ~~respaldo cifrado~~, ~~Fases 2b–2d~~ y ~~Fase 3 (3a, 3b, 3c)~~: hechos (ver secciones abajo).
2. **Fase 4:** plan de pruebas propuesto en `docs/09-plan-pruebas.md`, pendiente de aprobación de Francisco. Requiere autorizaciones aparte: VM temporal, 20 llamadas reales a OpenAI (≤ USD 0,50) y comprobaciones contra producción.
3. Encender la IA (`TABI_AI_ENABLED=on`): solo con autorización; Francisco dijo "todavía no" el 2026-12-11.
4. Desde el 2026-12-23: verificar a mano la tarea de Distribuidora Peumo (demo-cl); requiere un token de SM360 para la demo.
5. Proponer a Francisco una regla COB-R4 "deuda sobre límite de crédito" (el caso plantado C-PL04 no tiene regla en el diseño; hoy solo aparece por COB-R1 si tiene deuda vencida).

## Fase 2b (2026-12-08)
- `src/sm360core/`: reglas de tramos (mismos cortes que SM360 actual), foto diaria idempotente, métricas del contrato en SQL, API interna (`sm360-core:8000`), credenciales con hash (llave de ingesta `ik_`, token de servicio `st_`, el token fija la empresa), generador sintético con casos plantados C-PL01..05 y CLI.
- Migración `0002_sm360_core`. 65/65 pruebas en verde (WSL PG14). Desplegado en la VM con tenant `demo-cl`.
- Supuesto: la fecha de pago se deduce de las fotos diarias; un día sin foto adelanta la fecha. Notas de crédito y pagos (ORCT/ORIN) siguen sin extraer: `closed_reason` puede ser UNKNOWN.
- Pendiente menor: particiones mensuales de `ar_snapshots` (hoy todo cae en la partición por defecto; suficiente para el MVP).

## Fase 2c-1 (2026-12-08)
- `src/tabi/agents/`: `cobranzas.py` (reglas puras COB-D/R1/R2/R3 y plantillas de acción), `engine.py` (ejecución, idempotencia, recurrencia, evidencia, outbox, auditoría), `metrics_client.py` (HTTP al contrato, sin importar sm360core), `schedule.py` (diaria "M H * * *" en hora local).
- Migración `0003_agente_cobranzas`: definición COLLECTIONS 1.0.0 con parámetros por defecto en `rules`.
- Precisiones al diseño: COB-R2 exige atraso actual > 0 y alza ≥ 10 días; factor de deterioro = alza/30 acotado a [0,1]; tope de **10 acciones abiertas por responsable** (no por ejecución); COB-D detiene las reglas de negocio; TABI juzga la frescura con su propio umbral (36 h).
- Nivel 2: toda acción queda PROPOSED con aprobación humana; LLAMADA_SEGUIMIENTO y PROPONER_CONVENIO marcadas con efecto externo.
- 84/84 pruebas. En la VM, `demo-cl` (simulando 2026-12-08 12:00 UTC): 17 hallazgos, 10 acciones propuestas; ejecuciones repetidas no duplican. 7 acciones de más (error del tope, ya corregido) quedaron CANCELLED con evento y auditoría.
- Worker: `TABI_SM360_TOKENS` vacío, así que no programa nada todavía (la demo tiene datos congelados y solo generaría COB-D). Ejecución manual: `docker compose run --rm tabi-admin run --tenant demo-cl --simulate-now 2026-12-08T12:00:00+00:00`.

## Fase 2c-2 (2026-12-08)
- API firmada: `src/tabi/api/deps.py` (HMAC, nonces, idempotencia), `tf.py` (/v1/tf/actions, decision, ack, events), `admin.py` (suspender, reanudar, encolar, hallazgos, explain, runs), `actions_view.py` (contrato action.v1). Firma de referencia: `src/tabi/security.py`; guía y vector de prueba: `docs/05-api-thinksflow.md`.
- Migración `0004_api_tf`: `actions.external_project_id`; tabi_api puede cambiar SOLO `findings.status` (aprobar → IN_PROGRESS; ejecutada → PENDING_VERIFICATION).
- Precisiones: no se usa el estado DISPATCHED (el GET no cambia estado; ack pasa APPROVED → PENDING). El feed tiene un retardo de 60 s (`TABI_FEED_LAG_SECONDS`). El mapeo de estados de tarea TF es preliminar.
- `TABI_SECRETS_KEY` (Fernet) generada en la VM, solo en `.env`: **si se pierde, hay que reemitir todas las llaves**. Incluirla en el respaldo seguro pendiente.
- 97/97 pruebas. Prueba de humo en la VM (`scripts/smoke_api_tf.py`, llave temporal revocada): firma válida 200 (17 acciones de demo-cl), firma inválida 401.
