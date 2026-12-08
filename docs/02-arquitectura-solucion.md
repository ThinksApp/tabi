# TABI — Documento de Arquitectura de Solución (Fase 1)

**Versión:** 1.0 · **Fecha:** 2026-12-08 · **Estado:** aprobado por ThinksApp (ADR-001 a ADR-009)
**Base:** [01-diagnostico-tecnico.md](01-diagnostico-tecnico.md) · Decisiones: [03-registro-decisiones.md](03-registro-decisiones.md)

Convenciones: **[A]** aprobado por ThinksApp · **[R]** recomendado, pendiente de aprobación · **[V]** dato externo por verificar antes de implementar.

---

## 1. Principios aplicados

1. **El cálculo es determinístico y la IA solo redacta.** Toda cifra sale de SQL o código. El LLM no tiene herramientas, no ve datos personales y su salida se valida contra un esquema.
2. **Los productos se conocen solo por contratos.** SM360 y ThinksFlow (TF) no comparten base ni código, así que cada uno se puede vender por separado.
3. **Se reutiliza antes de construir.** Se aprovechan las reglas de aging de SM360 y la Bandeja de Acciones, la huella de idempotencia y los enlaces HMAC de TF.
4. **El MVP vive en un solo servidor.** Ni Kubernetes ni brokers de mensajería ni frameworks de agentes. Todo va en Docker para poder migrar.
5. **La seguridad empieza en el diseño:** aislamiento por empresa en la base, mínimo privilegio por agente e interruptor de suspensión.

## 2. Vista de componentes

```mermaid
flowchart LR
  subgraph Cliente["Servidor del cliente"]
    SAP[(SAP B1<br/>SQL Server / HANA)]
    CON[Conector SM360<br/>connector_date_based.py]
  end

  subgraph Vultr["Vultr Santiago — 1 VM Docker  [A]"]
    CADDY[Caddy<br/>TLS + reverse proxy]
    subgraph SM360["SmartMetrics360 Core (evoluciona el repo actual)"]
      ING[API de ingesta<br/>/ingest/*]
      MET[Metrics API<br/>solo lectura]
      SNAP[Job de fotos diarias<br/>snapshot_cartera]
    end
    subgraph TABI["Núcleo TABI (nuevo)"]
      SCH[Programador +<br/>cola Postgres]
      RUN[Runtime de agentes]
      RUL[Motor de reglas<br/>por agente]
      LLM[Pasarela IA<br/>seudonimización + presupuesto]
      FND[Registro de hallazgos<br/>+ idempotencia]
      ACT[Gestor de acciones<br/>+ outbox]
      VER[Motor de verificación]
      AUD[Auditoría + costos]
      API[API TABI]
    end
    PG[(PostgreSQL 16<br/>esquemas sm360 / tabi<br/>RLS por tenant)]
  end

  subgraph Google["Google (instalación TF por cliente)"]
    TF[ThinksFlow<br/>Apps Script]
    SH[(Sheets:<br/>Tareas, TABI_Acciones)]
  end

  OAI[[Proveedor LLM<br/>OpenAI  R]]

  SAP --> CON -->|HTTPS + API key| CADDY --> ING --> PG
  SNAP --> PG
  MET --> PG
  RUN --> MET
  SCH --> RUN --> RUL
  RUN --> LLM --> OAI
  RUN --> FND --> ACT
  VER --> MET
  FND & ACT & VER & RUN --> AUD --> PG
  TF -->|pull firmado HMAC<br/>cada 15 min| CADDY --> API --> ACT
  TF -->|eventos de estado| API
  TF --> SH
```

### 2.1 Responsabilidades

| Componente | Responsabilidad | Dueño | Nuevo o existente |
|---|---|---|---|
| Conector | Extraer de SAP de forma incremental (`CreateDate`/`UpdateDate`) | SM360 | Existente; se ajusta el destino |
| API de ingesta | Recibir, validar y guardar con `tenant_id` | SM360 | Existente; se corrige multiempresa y compatibilidad |
| Job de fotos | Guardar cada día la cartera abierta por empresa | SM360 | **Nuevo** (cierra la brecha B2) |
| Metrics API | Exponer KPIs y evidencia de solo lectura, con frescura de datos | SM360 | **Nuevo**; reutiliza las consultas actuales |
| Núcleo TABI | Agentes, hallazgos, acciones, verificación, auditoría | TABI | **Nuevo** |
| Adaptador TF | Traer acciones, crear tareas y reportar estados | TF | **Nuevo** (un archivo `.gs`) |

**SM360 sin TABI** sigue siendo un BI con su Analista. **TF sin TABI** sigue siendo gestión de proyectos. **TABI** necesita la Metrics API (de SM360 o de otro BI que cumpla el contrato) y un gestor de acciones (TF o, en el futuro, otro).

## 3. Integración entre plataformas

### 3.1 Patrón elegido [R]: TF consulta (pull) y reporta por HTTPS saliente

| Alternativa | Ventajas | Desventajas | Veredicto |
|---|---|---|---|
| Webhook TABI → `doPost` en TF | Inmediato | TF tendría que exponer un endpoint con `access: ANYONE`; Apps Script no permite leer encabezados HTTP, así que la firma tendría que viajar en el cuerpo; quedarían N endpoints por cliente | ✗ |
| **Pull TF → TABI (trigger de tiempo)** | **Sin endpoint nuevo en TF**; usa triggers que ya existen; TF controla su propia carga y cuotas; funciona igual si TF migra a Python | Latencia de hasta 15 min, aceptable para cobranzas | **✓** |
| Broker de mensajes (RabbitMQ/Kafka) | Desacople total | Sobredimensionado para el volumen; más infraestructura | ✗ (se reevalúa en la Fase 6) |
| Sheets API directa desde TABI | Sin cambios en el código de TF | TABI tendría credenciales de escritura sobre la planilla del cliente y se saltaría la validación de TF | ✗ |

**Dentro de TABI** los eventos se registran en la tabla `domain_events` (patrón *outbox*) y se procesan con una cola en PostgreSQL (`SELECT … FOR UPDATE SKIP LOCKED`). No hay broker externo.

### 3.2 Autenticación entre servicios
- **TF → TABI:** cada instalación TF tiene un `key_id` y un secreto de 32 bytes, guardado en Script Properties en TF y como hash más secreto cifrado en TABI. Cada solicitud se firma así:
  `X-TABI-Signature = HMAC-SHA256(secreto, METHOD \n PATH \n TIMESTAMP \n NONCE \n SHA256(body))`
  La ventana es de ±300 s y cada nonce se usa una sola vez (se guarda 10 min). Cada clave tiene alcance (scopes) y queda limitada a un `tenant_id`.
- **Conector → SM360:** API key por empresa, guardada como hash SHA-256 y comparada con `hmac.compare_digest`, con alcance `ingest:*` y rotación sin corte (dos claves activas a la vez).
- **TABI → Metrics API:** red interna de Docker más un token de servicio. La Metrics API no se publica a internet en el MVP.
- **TABI → LLM:** clave del proveedor solo en la pasarela IA.

### 3.3 Idempotencia
| Nivel | Clave | Efecto |
|---|---|---|
| Hallazgo | `finding_key = SHA256(tenant · agente · regla · tipo_entidad · id_entidad)` | Una sola fila **abierta** por clave (índice único parcial). Una nueva ejecución **actualiza** la observación, no crea otro hallazgo |
| Acción | `action_key = SHA256(finding_id · plantilla_acción · ciclo)` | Una acción por plantilla y ciclo del hallazgo |
| API | Encabezado `Idempotency-Key` en todo POST | Repetir la misma solicitud devuelve la respuesta guardada (24 h) |
| TF | `ID_Accion_TABI` en `TABI_Acciones` | Antes de crear la tarea, TF busca ese ID dentro del bloqueo `LockService`. Si ya existe, solo confirma (ack) |

### 3.4 Hallazgos recurrentes
- **Actualizar:** el hallazgo sigue abierto y la nueva ejecución agrega una `finding_observation` (valor, evidencia y fecha de los datos). Si la severidad sube, se emite `finding.escalated`.
- **Agrupar:** en cobranzas, **un hallazgo por cliente** con sus documentos como evidencia, nunca uno por factura. Además hay un hallazgo de cartera por empresa. Así se evita la sobrecarga de alertas.
- **Cerrar:** solo lo cierra el motor de verificación o un humano (`dismissed`, con motivo obligatorio).
- **Reabrir:** si la misma `finding_key` reaparece dentro de la ventana de recurrencia (90 días por defecto), se crea un hallazgo nuevo con `recurrence_of` y la marca `recurrente`, y su prioridad sube un nivel. Fuera de la ventana se trata como hallazgo nuevo.

## 4. Ciclo de vida

Hay **dos máquinas de estado separadas**, como pide el brief (sección 5, capa 6): el estado de la **acción** y el **resultado** del problema.

```mermaid
stateDiagram-v2
  direction LR
  state "Acción" as A {
    [*] --> propuesta
    propuesta --> aprobada: humano (nivel 2)\no política (nivel 3)
    propuesta --> rechazada
    aprobada --> despachada: TF la trae
    despachada --> pendiente: TF crea la tarea
    pendiente --> en_ejecucion
    en_ejecucion --> ejecutada
    pendiente --> vencida: fecha objetivo superada
    en_ejecucion --> vencida
    vencida --> en_ejecucion
    ejecutada --> [*]
    rechazada --> [*]
  }
```

```mermaid
stateDiagram-v2
  direction LR
  state "Resultado del hallazgo" as R {
    [*] --> abierto
    abierto --> en_gestion: acción aprobada
    en_gestion --> pendiente_verificacion: acción ejecutada\no fin del período de observación
    pendiente_verificacion --> resuelto: ≥ criterio de éxito
    pendiente_verificacion --> parcialmente_resuelto
    pendiente_verificacion --> persistente
    pendiente_verificacion --> no_verificable: sin datos frescos\no evidencia ambigua
    persistente --> en_gestion: nueva acción
    parcialmente_resuelto --> en_gestion
    abierto --> descartado: humano, con motivo
    resuelto --> [*]
  }
```

`recurrente` es una **marca** del hallazgo (`recurrence_of` no nulo), no un estado.

## 5. Secuencias principales (MVP Cobranzas)

### 5.1 Detección diaria
```mermaid
sequenceDiagram
  autonumber
  participant S as Programador TABI
  participant R as Runtime (Agente Cobranzas)
  participant M as SM360 Metrics API
  participant G as Pasarela IA
  participant F as Registro de hallazgos
  participant A as Gestor de acciones
  S->>R: run(tenant, agent_instance) [07:00 CLT]
  R->>R: ¿agente activo? ¿presupuesto IA disponible?
  R->>M: GET /collections/freshness
  alt datos con más de 36 h
    R->>F: hallazgo técnico "datos desactualizados" (sin acciones de negocio)
  else datos frescos
    R->>M: GET /collections/open-items?as_of=hoy
    R->>M: GET /collections/payment-behavior
    R->>R: reglas determinísticas: umbrales, puntaje, impacto estimado
    R->>G: redactar(hallazgos seudonimizados, catálogo de acciones permitidas)
    G-->>R: JSON validado (causas = hipótesis, acción ∈ catálogo)
    R->>F: upsert por finding_key (+ observación y evidencia)
    F->>A: proponer acción si no existe action_key
    A->>A: nivel 2: queda "propuesta" · nivel 3: "aprobada" si la política lo permite
  end
  R->>R: registrar ejecución: tokens, costo, duración, errores
```

### 5.2 Aprobación y despacho a ThinksFlow
```mermaid
sequenceDiagram
  autonumber
  participant T as Trigger TF (cada 15 min)
  participant TF as Adaptador TF (Apps Script)
  participant API as API TABI
  participant U as Responsable humano
  T->>TF: tabiSincronizar()
  TF->>API: GET /v1/tf/actions?cursor=… (firmado)
  API-->>TF: acciones "propuesta" y "aprobada" del tenant
  TF->>TF: LockService · ¿existe ID_Accion_TABI? → no duplicar
  TF->>TF: propuesta → fila en TABI_Acciones (Bandeja, PENDIENTE_REVISION)
  U->>TF: Aprueba o rechaza en la Bandeja (sesión SEC-001)
  TF->>API: POST /v1/tf/actions/{id}/decision (usuario, decisión, motivo)
  API-->>TF: 200 (acción aprobada)
  TF->>TF: crearTarea() en el proyecto "Acciones Empresariales" con responsable y fecha
  TF->>API: POST /v1/tf/actions/{id}/ack {tf_task_id}
```

### 5.3 Seguimiento y verificación
```mermaid
sequenceDiagram
  autonumber
  participant TF as Adaptador TF
  participant API as API TABI
  participant V as Motor de verificación
  participant M as SM360 Metrics API
  TF->>API: POST /v1/tf/actions/{id}/events (estado, avance, comentario)
  API->>API: acción → ejecutada · hallazgo → pendiente_verificacion
  Note over V: Se ejecuta a diario. Espera el período de observación (14 días por defecto)
  V->>M: GET /collections/documents/status?ids=… (as_of = hoy)
  V->>V: compara con la línea base del hallazgo y aplica el criterio de éxito
  V->>API: resultado: resuelto / parcial / persistente / no_verificable
  V->>API: impacto verificado = reducción de saldo de los documentos del hallazgo
```

## 6. Agente de Cobranzas (diseño MVP)

### 6.1 Reglas determinísticas (los parámetros son configurables por empresa)
| Regla | Condición por defecto | Criticidad |
|---|---|---|
| `COB-R1` Cliente con deuda vencida relevante | saldo vencido del cliente ≥ máx(1% de la cartera vencida, CLP 1.000.000) | Por tramo de antigüedad: 1–30 baja, 31–60 media, 61–90 alta, >90 crítica (mismas reglas que `riesgo_por_dias` de SM360) |
| `COB-R2` Deterioro de pago | días promedio de atraso de los últimos 90 días ≥ 1,5 × los de los 90 días anteriores, con al menos 3 documentos | media |
| `COB-R3` Cartera vencida de la empresa | % vencido > umbral del tenant, o tramo >60 días que crece frente a la foto de hace 30 días | alta |
| `COB-D` Datos no confiables | frescura > 36 h, o diferencia entre conector y foto | técnico |

**Prioridad** = saldo vencido × peso del tramo × (1 + factor de deterioro). Se trabajan los N primeros por responsable (N = 10 por defecto), para no saturar a nadie.

**Impacto:**
- *Potencial* = saldo vencido.
- *Estimado* = Σ saldo × tasa de recuperación del tramo. Las tasas se configuran por tenant y, sin historial, se usan valores conservadores marcados como supuestos.
- *Verificado* = reducción efectiva del saldo de esos documentos tras la acción. No se atribuye al agente: se informa como "reducción observada durante la gestión".

### 6.2 Uso de IA (acotado)
- **Entrada:** hechos calculados y seudonimizados (`CLIENTE_07`, sin RUT ni nombre), catálogo cerrado de acciones (`LLAMADA_SEGUIMIENTO`, `CORREO_RECORDATORIO_INTERNO`, `REVISAR_CONDICIONES_CREDITO`, `ESCALAR_A_GERENCIA`, `PROPONER_CONVENIO`) e historial del cliente en forma agregada.
- **Salida (structured output validado):** `acción ∈ catálogo`, `justificación`, `posibles_causas[] {texto, tipo: hipótesis|evidencia, evidencia_ref}` y `confianza ∈ {baja, media, alta}`.
- **Validación posterior:**
  - Si el texto contiene números que no existen en los hechos, la respuesta se rechaza.
  - Si la acción no está en el catálogo, se rechaza.
  - Si falla dos veces, se usa una **plantilla determinística**: el agente funciona igual sin IA.
- **Presupuesto:** tope mensual en USD por agente y tenant. Al alcanzarlo se pasa al modo plantillas.

### 6.3 Lo que el agente NO puede hacer (MVP)
Escribir en el ERP, contactar a clientes finales, aprobar sus propias acciones ni cambiar su configuración o sus permisos. Estas restricciones se imponen con roles de base de datos y validación en la API, no solo en el prompt.

## 7. Modelo de autonomía

| Nivel | Qué puede hacer el agente | MVP |
|---|---|---|
| 1 Observación | Crear y actualizar hallazgos | ✓ |
| 2 Recomendación | Proponer acciones, que requieren aprobación humana en la Bandeja de TF | ✓ **por defecto** |
| 3 Ejecución supervisada | Aprobar automáticamente las acciones internas incluidas en la política (`allowed_auto_actions`): por ejemplo, crear una tarea de seguimiento con monto ≤ X | ✓ opcional, por tenant |
| 4 Automatización controlada | — | ✗ fuera del MVP |

- El nivel efectivo es el **mínimo** entre el nivel del tenant, el del agente y el de la acción.
- Las acciones externas (contactar al cliente final) **siempre** exigen nivel 2.
- Los permisos solo los cambia un usuario con rol `tabi_admin`. El rol de base de datos del runtime no tiene `UPDATE` sobre `agent_instances` ni `agent_permissions`.
- **Interruptor:** `agent_instances.status = suspended` y la bandera global `TABI_KILL_SWITCH` se revisan antes de cada paso. Suspender es una sola llamada de API o un `UPDATE`.

## 8. Seguridad y gobernanza

| Control | Implementación en el MVP |
|---|---|
| Aislamiento por empresa | `tenant_id` en todas las tablas y **Row Level Security** de PostgreSQL con `current_setting('app.tenant_id')`, fijado por transacción. Hay pruebas automáticas de fuga entre tenants |
| Mínimo privilegio | Roles de base de datos separados: `sm360_ingest`, `sm360_reader`, `tabi_runtime`, `tabi_api` y `tabi_admin`. Ninguno es superusuario |
| Secretos | Archivo `.env` con permisos 600 en la VM; claves de integración cifradas (Fernet) en la base. Fase 6: gestor de secretos |
| Transporte | TLS 1.2 o superior con Caddy (Let's Encrypt). PostgreSQL sin puerto público |
| Servidor | SSH solo con llave, firewall de Vultr (puertos 22 restringido, 80 y 443), actualizaciones automáticas de seguridad, sin root por SSH |
| Auditoría | Tabla `audit_log` de solo inserción, con encadenamiento por hash (`prev_hash`). Registra quién, qué, cuándo, antes y después |
| Inyección de instrucciones | El LLM **no tiene herramientas**. Los datos del ERP van delimitados y seudonimizados. La salida se valida contra un esquema y un catálogo cerrado |
| Fuga de datos | Seudonimización antes del LLM; sin RUT, nombres ni correos hacia el proveedor. Los logs no guardan payloads con datos personales |
| Datos personales | Inventario de tratamientos, retención configurable (por defecto: evidencias 24 meses y prompts 90 días) y borrado por tenant |
| Respaldos | Respaldos automáticos de Vultr más `pg_dump` cifrado diario fuera de la VM [V: Object Storage de Vultr en Santiago u otra región]. Restauración probada en la Fase 4 |
| Costos de IA | Tabla `llm_calls` (tokens, modelo, costo), con tope por agente y tenant |

### 8.1 Marco legal (por validar con un abogado; **no** se declara cumplimiento)
- **Ley 21.719 (datos personales):** las facturas incluyen datos de deudores que pueden ser personas naturales (nombre, RUT). En ese caso, ThinksApp actúa como **encargado de tratamiento** del cliente. Esto implica: contrato de encargo, instrucciones documentadas, seguridad adecuada, aviso de brechas al responsable y gestión de subencargados (Vultr, proveedor LLM). La seudonimización antes del LLM reduce la transferencia internacional de datos personales a OpenAI, y alojar en Santiago la simplifica. **[V]** Confirmar la vigencia y el reglamento de la Agencia de Protección de Datos.
- **Ley 21.663 (ciberseguridad):** las obligaciones directas recaen en prestadores de servicios esenciales y operadores de importancia vital calificados. **[P]** Probablemente ThinksApp no lo es, pero puede heredar exigencias por contrato si un cliente sí lo es. Se adopta como buena práctica: procedimiento de incidentes con plazos compatibles con la ley.
- **Datos de ALO GROUP y otros clientes:** no se usan. El MVP trabaja con un generador sintético propio.

## 9. Tecnología seleccionada

| Pieza | Elección [R] | Motivo | Alternativa descartada |
|---|---|---|---|
| Lenguaje y API | Python 3.12, FastAPI, Pydantic v2 | El mismo stack de SM360; el equipo ya lo usa | Node: duplica competencias |
| Base de datos | PostgreSQL 16 con RLS | Ya se usó en SM360; tiene RLS, JSONB y colas `SKIP LOCKED` | MySQL de cPanel: sin RLS ni procesos persistentes |
| Migraciones | Alembic | Estándar con SQLAlchemy | — |
| Cola y programador | Tablas Postgres más un proceso worker (APScheduler para cron) | Cero infraestructura extra | Celery/Redis o RabbitMQ: innecesarios a este volumen |
| Agentes | **Framework propio liviano** (ver ADR-003) | 1 a 3 agentes con flujos fijos; control total de costos y permisos | LangGraph, CrewAI, OpenAI Agents SDK: dependencia y abstracción sin beneficio en el MVP |
| Reglas | Código Python por regla más parámetros JSON por tenant | Verificable y versionado | Motor de reglas externo (Drools, etc.) |
| LLM | Interfaz `LLMProvider`; primera implementación OpenAI (cuenta existente) con structured outputs **[V: modelo y precio vigentes]** | Ya usado en SM360 y TF | Modelo local: costo de GPU |
| RAG / MCP | **No en el MVP** | El agente no necesita documentos ni herramientas | Se reevalúa con el Agente de Control de Gestión |
| Observabilidad | Logs JSON más las tablas `agent_runs` y `llm_calls`, y monitor externo de disponibilidad | Suficiente para una VM | OpenTelemetry completo (Fase 6) |
| Infraestructura | **Vultr Santiago [A]**, Docker Compose y Caddy | Datos en Chile, costo bajo, portable | — |

## 10. Estimación preliminar de costos mensuales [V: confirmar en la página oficial de Vultr y OpenAI]

| Ítem | Supuesto | USD/mes |
|---|---|---|
| VM Vultr Santiago | 2 vCPU / 4 GB / 80 GB | ≈ 20–24 |
| Respaldos automáticos | ≈ +20% de la VM | ≈ 4–5 |
| Almacenamiento de respaldos externos | < 50 GB | ≈ 1–6 |
| LLM (MVP, 1 tenant) | ≈ 30 hallazgos/día × ~1,5 k tokens | < 5 |
| **Total MVP** | | **≈ USD 30–40 + IVA 19%** |

El costo marginal por tenant adicional en la misma VM es principalmente el LLM más almacenamiento, del orden de USD 2–10 al mes con un tope configurable.

## 11. Roadmap

| Fase | Entregable | Criterio de salida |
|---|---|---|
| 1 (actual) | Este documento, ADR, contratos, modelo de datos | Aprobación de ThinksApp |
| 2a | Repo `tabi`, Docker Compose, VM Vultr endurecida, migraciones, RLS, auditoría | Pruebas de aislamiento en verde |
| 2b | SM360: multiempresa, fotos diarias, Metrics API, corrección de ingesta | Datos sintéticos cargados y fotos de 60 días simuladas |
| 2c | Núcleo: registro de agentes, ejecuciones, hallazgos, acciones, outbox, API firmada | Ejecuciones repetidas sin duplicados |
| 2d | Adaptador TF (`tabiSincronizar.gs`, hoja `TABI_Acciones`, Bandeja) en una instalación TF de **prueba** | Una acción aprobada genera exactamente una tarea |
| 3 | Agente de Cobranzas: reglas, pasarela IA, verificación, informe ejecutivo | Ciclo completo con datos sintéticos |
| 4 | Pruebas (unitarias, integración, seguridad, aislamiento, recuperación, costos y calidad) | Plan de pruebas aprobado y ejecutado |
| 5 | Piloto con una empresa autorizada | Línea base y umbrales acordados antes de partir |
| 6 | Más agentes, Centro de Inteligencia, otros ERP | Según los resultados del piloto |

## 12. Decisiones pendientes de esta fase
Ninguna: ADR-001 a ADR-009 aprobados el 2026-12-08.
