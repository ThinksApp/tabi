# TABI — Documento de Diagnóstico Técnico (Fase 0)

**Versión:** 0.1 · **Fecha:** 2026-12-04 · **Estado:** borrador para revisión

## 0. Alcance y fuentes

| Fuente | Ubicación | Estado |
|---|---|---|
| SmartMetrics360 (SM360) | `sources/SmartMetrics360`, clon de `github.com/ThinksApp/SmartMetrics360`, commit `16e98fe` (2026-12-03) | Leído completo (40 archivos, ~6.200 líneas) |
| ThinksFlow (TF) | `sources/ThinksFlow/ThinksFlow_Codigo_Fuente_Completo_20261204-140804.txt` (99 archivos, ~55.000 líneas) | Leídos los módulos de arquitectura, seguridad, tareas, IA y agentes. No se revisó toda la interfaz HTML |
| "Esquema Base de datos SM360" | `sources/Esquema Base de datos SmartMetrics360/` | **No contiene un esquema.** Contiene versiones antiguas de los scripts del conector y del ETL (fechas de feb. a jun. de 2026), más `SBODemoCL_final.bak` (431 MB, respaldo SQL Server de la base de demo de SAP B1) |

Convenciones: **[H]** hecho verificado en el código · **[P]** hipótesis por confirmar · **[D]** decisión pendiente.

No se modificó ningún sistema. Todo el trabajo fue de solo lectura.

---

## 1. SmartMetrics360: estado real

### 1.1 Infraestructura
- **[H]** Desde el 2 y 3 de diciembre de 2026 la producción corre en **hosting compartido cPanel (Hostingnet)**: FastAPI sobre Passenger mediante `a2wsgi`, con base de datos **MySQL `thinksap_sm360`**. El proyecto GCP `smartmetrics360-prod` quedó cerrado (es recuperable hasta el 2027-01-02).
- **[H]** La VM con PostgreSQL 16, el ETL y Superset (`docker-compose.yml`) **ya no existe**. Por eso no hay un esquema PostgreSQL vigente que exportar. El esquema se puede **reconstruir desde el código** (`etl/db.py`, `api/main.py`, `api/demo_leads.py`).
- **[H]** La demo funciona con **datos congelados**: se copiaron una sola vez de PostgreSQL a MySQL y `SM360_FECHA_DATOS` fija la fecha de referencia.
- **[H]** Los despliegues se hacen con cPanel Git Version Control (`.cpanel.yml`) y no existe CI.

### 1.2 Flujo de datos
Existen **dos flujos que no se conectan**:

| Flujo | Qué hace | Tablas destino | Estado |
|---|---|---|---|
| A. Conector Windows (`connector/`) | Lee SAP B1 SQL Server en el servidor del cliente y llama por HTTPS a `/ingest/*` con `x-api-key` | `invoices`, `accounts_receivable`, `fact_purchases`, `connector_state` | **[P] Muy probablemente roto en cPanel:** `api/main.py` usa `sqlalchemy.dialects.postgresql.insert(...).on_conflict_do_update`, que no compila en MySQL. No se ha probado |
| B. ETL (`etl/extract_oinv.py`) | Lee SAP directamente (MSSQL o HANA) y **borra y recarga** las tablas analíticas | `facturacion_clientes`, `fact_cobranzas`, `fact_riesgo_cliente`, `fact_inventory`, `fact_compras` | Inactivo: corría en la VM eliminada |

- **[H]** El Analista, el Panel de Cobranza y la landing leen **solo** las tablas del flujo B.
- **[H]** El incremental por `CreateDate`/`UpdateDate` existe únicamente en el conector (flujo A, "ayer"). El ETL usa `lookback_days: 4000` más un reemplazo total.
- **[H]** El ETL usa SAP: OINV+OCRD (facturas de clientes), OITW+OITM (inventario), OPOR/OPDN/OPCH (compras). **No extrae** pagos recibidos (ORCT/RCT2), notas de crédito (ORIN), asientos (OJDT) ni presupuestos.
- **[H]** El saldo abierto se calcula como `DocTotal - PaidToDate` de OINV.

### 1.3 Modelo de datos relevante para cobranzas
`fact_cobranzas` (definida en `etl/db.py`): `sociedad, pais, doc_entry (PK), doc_num, fecha_documento, fecha_vencimiento, cliente_codigo, cliente_nombre, monto_original, saldo_actual, dias_vencidos, bucket_aging, estado_riesgo, updated_at`.

- **[H]** La clave primaria es solo `doc_entry`: **no incluye empresa**. Dos empresas con el mismo `DocEntry` chocarían.
- **[H]** Ninguna consulta filtra por `sociedad`. **El modelo analítico es de una sola empresa.**
- **[H]** La tabla es una **foto que se sobrescribe**: no guarda historial. No se puede saber cuándo se pagó un documento ni comparar períodos.
- **[H]** Las tablas de ingesta (flujo A) sí tienen `client_id` en la clave.

### 1.4 Lógica reutilizable
- **[H]** Reglas determinísticas de riesgo por días de atraso (`riesgo_por_dias`: Controlado/Bajo/Medio/Alto/Crítico), compartidas por el ETL, el Panel y el Analista.
- **[H]** `get_estado_cartera()`: cartera abierta y vencida, porcentaje vencido, top 5 clientes y concentración en los 2 mayores deudores, todo en SQL.
- **[H]** `panel_cobranza.datos_cobranza()`: consulta compatible con PostgreSQL y MySQL.
- **[H]** El Analista Virtual (`/ai/ask`) usa OpenAI `gpt-4.1-mini` (Responses API), selecciona áreas por palabras clave e inyecta los datos en JSON. Sus instrucciones exigen no inventar cifras. Devuelve `data_used`, lo que lo hace verificable.

### 1.5 Seguridad
- **[H]** Las API keys de clientes viven en una variable de entorno (`cliente=token,...`) y se comparan con `==`, que no es tiempo constante. No hay rotación, alcance (scopes) ni expiración.
- **[H]** Las credenciales SQL del conector se guardan cifradas con Fernet (`connector_config.sql_password_enc`). Buena práctica.
- **[H]** `/panel/cobranza/datos` no exige autenticación. Hoy es aceptable porque sirve datos demo, pero no lo sería con datos reales.
- **[H]** El registro de leads incluye consentimiento y política de privacidad.
- **[H]** No hay usuarios, roles ni MFA en SM360. Solo hay API keys por cliente y tokens de demo.
- **[H]** No hay pruebas automatizadas.

## 2. ThinksFlow: estado real

### 2.1 Arquitectura
- **[H]** Es un Web App de Apps Script (V8) que se ejecuta como `USER_DEPLOYING`, con acceso `ANYONE`, sobre una planilla de Google (hojas como tablas) y Drive para documentos.
- **[H]** **Hay una instalación por cliente** (ENT-001: `entornoExportarEstructura` / `entornoInicializar`), con su propia planilla, carpeta y propiedades. **El aislamiento entre clientes es físico, por proyecto Apps Script.** Es una buena noticia para la seguridad, pero implica que la integración debe conocer N endpoints, uno por cliente.
- **[H]** **No existe `doPost`.** No hay API de entrada para sistemas externos. Solo existe `doGet` (la interfaz y los enlaces firmados del correo diario).
- **[H]** No hay ninguna referencia a SmartMetrics360 en el código de TF.
- **[H]** Escopos OAuth amplios: `drive` completo, `gmail.send`, `script.projects`, `script.external_request`.

### 2.2 Seguridad (más madura que SM360)
- **[H]** SEC-001: inicio de sesión propio con código por correo. Códigos y tokens se guardan como hash SHA-256 con pepper, hay límites de intentos y la sesión expira tras 6 h de inactividad o 7 días como máximo.
- **[H]** SEC-002: `tfExigirEjecucionInterna_` bloquea las llamadas directas con `google.script.run`. Todo pasa por `tfApi(token, funcion, args)` con una lista blanca (`TF_API_PERMITIDAS`).
- **[H]** Hay roles, permisos y acceso por proyecto (`exigirAccesoProyecto`).
- **[H]** Los enlaces de acción por correo están firmados con HMAC-SHA256, son específicos por usuario y tarea, y expiran a las 48 h.
- **[H]** Usa `LockService` en todas las escrituras.

### 2.3 Modelo de gestión
- **[H]** Hojas: `PoI_Publicados` (proyectos), `Tareas` (35 columnas), `Riesgos`, `Issues`, `Cambios`, `Documentos`, `Costos_Tareas`, `Usuarios`, `Roles`, `Permisos`, `Parámetros`, `Alertas_Email`, `IA_Diagnosticos`, `AG_AccionesSeguimiento`.
- **[H]** **Toda tarea, riesgo e issue exige `ID_PoI`** (un proyecto). No hay manera nativa de registrar una acción sin proyecto. Esto confirma la necesidad planteada en la sección 5 del brief.
- **[H]** Estados de tarea: Pendiente, Asignada, En ejecución, entre otros. Tiene responsable, correo, prioridad, fechas, avance, bloqueo e hitos.

### 2.4 Agentes existentes en TF (relevante: ya hay patrones probados)
| Módulo | Qué hace | Efectos |
|---|---|---|
| AG-001 `agenteProyectos` | Propone actualizaciones de tareas | Solo lectura |
| AG-002A `agenteAcciones` | Valida una propuesta contra la tarea actual (CONFLICTO/VIGENTE/SIN_CAMBIOS, control de concurrencia por `ultimaActualizacion`) | Solo lectura; "una propuesta del navegador no es una autorización" |
| AG-003 `agenteSupervision` + `agenteBandeja` | Hallazgos proactivos por proyecto y **Bandeja de Acciones Proactivas** (PENDIENTE_REVISION / EN_GESTION / RESUELTA / DESCARTADA; prioridad ALTA/MEDIA/BAJA) | Calcula al consultar |
| AG-003.7 `agenteSeguimiento` | Persiste las acciones en `AG_AccionesSeguimiento` con **`Huella_Hallazgos` (idempotencia)**, versión y control de notificaciones | Escritura controlada |
| AG-CORE-001 `agenteMotorDiario` | Consolida diariamente las tareas por responsable | Solo lectura |
| COM-001/002 `alertaDiaria`, `agenteCorreoDiario` | Correo diario con enlaces de acción | Envío con interruptores PRUEBA/PILOTO/TODOS |
| AG-WA-001 | Compone mensajes de WhatsApp (sin envío) y referencia la Graph API de Meta | Solo composición |
| AG-DOC-014/015/016 | Lectura de documentos, extracción de PDF e interpretación de compromisos con IA | Solo análisis |
| `iaProveedor` | Capa única de IA: OpenAI `gpt-5-mini` (Responses API), preparada para varios proveedores | — |

**Conclusión:** TF ya tiene, a escala de proyecto, el embrión de la capa 5 y parte de la capa 3: bandeja de acciones, estados, huella de idempotencia, propuesta → validación → confirmación, interruptores de envío y una capa de proveedor de IA. **Hay que reutilizar ese diseño, no duplicarlo.**

## 3. Verificación de las premisas del brief

| Premisa del brief | Resultado |
|---|---|
| SM360 se integra con SAP B1 | **[H] Parcial.** El código existe (SQL Server y HANA), pero hoy no hay ninguna sincronización activa |
| PostgreSQL como repositorio analítico | **[H] Ya no.** Producción usa MySQL en cPanel con datos congelados |
| Sincronización incremental por `CreateDate`/`UpdateDate` | **[H] Solo en el conector (flujo A)**, que probablemente no funciona sobre MySQL. El ETL hace un reemplazo total |
| Sincronización diaria | **[H] Diseñada; no opera hoy** |
| Analista Virtual con IA | **[H] Sí**, en modo demo con límite de preguntas |
| Analítica predictiva y detección de desviaciones | **[H] No existe** en el código. Solo hay estado actual y aging |
| TF: Gantt, Kanban, tareas, riesgos, issues, cambios, documentos, costos | **[H] Sí** (backend presente; la interfaz no se revisó a fondo) |
| TF: Diagnóstico Ejecutivo con IA | **[H] Sí** (`iaPortafolios`, `IA_Diagnosticos`) |
| TF: API de integración | **[H] No existe** |
| Multiempresa | SM360 **[H] no** en la capa analítica. TF **[H] sí**, una instalación por cliente |

## 4. Brechas para el MVP de Cobranzas

| # | Brecha | Gravedad | Componente |
|---|---|---|---|
| B1 | No hay entorno donde correr agentes programados (cPanel compartido no sirve para procesos persistentes ni colas) | **Bloqueante** | Infra |
| B2 | No hay historial de cartera (foto sobrescrita), así que **no se puede verificar un resultado** | **Bloqueante** | SM360 |
| B3 | El modelo analítico no tiene empresa en la clave ni en los filtros | **Bloqueante** para más de un cliente; no para un MVP sintético de una sola empresa | SM360 |
| B4 | TF no tiene API de entrada | **Bloqueante** | TF |
| B5 | TF exige un proyecto para toda acción | Alta (se puede rodear con un "proyecto contenedor" en el MVP) | TF |
| B6 | Los dos flujos de datos de SM360 están desconectados y la ingesta probablemente falla en MySQL | Alta | SM360 |
| B7 | No hay pagos (ORCT) ni notas de crédito (ORIN): no se distingue "pagado" de "anulado por NC" | Media (para el MVP basta `PaidToDate` con historial) | SM360 |
| B8 | La autenticación entre servicios es débil (keys en variable de entorno, sin alcance) | Media | Transversal |
| B9 | No hay pruebas ni CI en ninguno de los dos productos | Media | Transversal |
| B10 | No hay datos sintéticos propios. `SBODemoCL` es la base de demo estándar de SAP: sirve como fuente, pero hay que confirmar su licencia y uso para demos comerciales | Media | Datos |

## 5. Componentes reutilizables

1. Las consultas de SAP B1 (MSSQL y HANA) de `etl/sap.py` y el conector con watermark (`connector_state`).
2. Las reglas de aging y riesgo y las consultas de cartera de SM360.
3. Del Analista: el patrón "datos en JSON → LLM → `data_used`".
4. De TF: el contrato propuesta/validación/confirmación (AG-002A), la Bandeja de Acciones y `AG_AccionesSeguimiento` con huella, los interruptores PRUEBA/PILOTO/TODOS, los enlaces HMAC, `iaProveedor` y el login SEC-001.
5. `anclar_demo.py`, para mantener viva la base demo de SAP.

## 6. Implicancias para la arquitectura (para la Fase 1)

1. **El núcleo TABI necesita un hogar propio.** Ni cPanel compartido ni Apps Script sirven para orquestación persistente. Opciones: VPS pequeño con Docker y PostgreSQL (lo más parecido a lo que ya existió), o PaaS administrado. **[D]**
2. **Repositorio analítico:** volver a PostgreSQL para TABI y SM360 real, y dejar MySQL en cPanel solo para la demo pública. **[D]**
3. **Integración con TF:** agregar en TF un `doPost` mínimo con firma HMAC por instalación, timestamp anti-replay e idempotency key. La alternativa es que TF consulte periódicamente al núcleo TABI (pull por trigger), que **no expone un endpoint nuevo** en TF y aprovecha los activadores que ya existen. **[D]** Recomendación preliminar: **pull desde TF**, por seguridad y por las cuotas de Apps Script.
4. **Acciones sin proyecto:** extender `AG_AccionesSeguimiento` y la Bandeja a "acciones empresariales" (`ID_PoI` opcional y origen = TABI) en lugar de crear un módulo nuevo. **[D]**
5. **Historial:** agregar fotos diarias de cartera (`snapshot_cartera` por empresa y fecha) como requisito previo a cualquier verificación.

## 7. Antecedentes aún faltantes

- Costos mensuales actuales (hosting, OpenAI, Google Workspace).
- Si existe hoy algún cliente real con SM360 o TF en producción, o si todo es demo.
- La URL y el entorno de la instalación TF "Comercial" que se usaría para pruebas.
- La licencia de uso de `SBODemoCL` para demos comerciales.
- Restricciones de Workspace: cuenta personal o dominio, y cuotas de Apps Script aplicables.
