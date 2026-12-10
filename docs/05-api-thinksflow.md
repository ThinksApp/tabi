# TABI — API para ThinksFlow (guía de integración, Fase 2c-2)

Contrato completo: `contracts/tabi-api.v1.yaml` y `contracts/action.v1.schema.json`.
Base: `https://tabi.thinksapp.cl` (pendiente del DNS). TABI **nunca** llama a TF: TF hace pull cada 15 minutos (ADR-004).

## 1. Llave de integración
- Se crea en el servidor: `docker compose run --rm tabi-admin create-integration-key --tenant <empresa> --client thinksflow --scopes tf.actions`.
- Entrega `key_id` (`tk_` + 12) y un secreto que se muestra **una sola vez**. Va a las Script Properties de esa instalación TF.
- En TABI el secreto queda cifrado (Fernet, `TABI_SECRETS_KEY`). La llave fija la empresa y el alcance.
- Revocar: `tabi-admin revoke-integration-key --key-id tk_...`.

## 2. Firma de cada solicitud
Encabezados: `X-TABI-Key-Id`, `X-TABI-Timestamp` (segundos Unix, ±300 s), `X-TABI-Nonce` (hex de 32 a 128 caracteres, de un solo uso), `X-TABI-Signature`.

```
firma = hex( HMAC-SHA256( secreto, METHOD + "
" + PATH_CON_QUERY + "
" + TIMESTAMP + "
" + NONCE + "
" + hex(SHA256(cuerpo)) ) )
```
- `PATH_CON_QUERY` es exactamente lo que viaja en la URL después del dominio (p. ej. `/v1/tf/actions?limit=50&cursor=...`).
- El cuerpo se firma byte a byte: firmar y enviar **el mismo** string JSON. En GET, el cuerpo es vacío.
- Todo POST lleva `Idempotency-Key` (UUID). Reintentar con la misma clave devuelve la respuesta original (24 h).
- Cualquier falla de autenticación responde 401 `firma inválida`, sin más detalle.

**Vector de prueba** (para validar la implementación en Apps Script):

| Campo | Valor |
|---|---|
| secreto | `secreto-de-ejemplo-NO-usar` |
| método | `POST` |
| path | `/v1/tf/actions/0b6f1c2e-0000-4000-8000-000000000001/ack` |
| timestamp | `1796774400` |
| nonce | `00112233445566778899aabbccddeeff` |
| cuerpo | `{"task_id":"TAR-000123","project_id":"POI-0042"}` |
| SHA256(cuerpo) | `8053d546e627ebe60cf3570898d86c56f97ce304a80c549f0b77211e12203b45` |
| **firma esperada** | `f4168e473fc266a83c7c592e94563902fee944a84692a8267fd61f6fe38100bc` |

En Apps Script: `Utilities.computeHmacSha256Signature(mensaje, secreto)` y `Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, cuerpo)`. Ambos devuelven bytes con signo, así que hay que convertirlos a hex con `(b & 0xff)`.

## 3. Flujo
1. `GET /v1/tf/actions?cursor=<último>&limit=50`: acciones nuevas o modificadas, ordenadas por `(updated_at, action_id)`. Hay que guardar `next_cursor`. Se omiten los cambios de los últimos 60 s, que pueden estar sin confirmar; aparecen en el siguiente pull. TF descarta versiones antiguas comparando `version`.
2. `PROPOSED` → se muestra en la Bandeja. La persona decide con `POST /v1/tf/actions/{id}/decision`, enviando `{decision, decided_by, expected_version, reason?, owner_email?, due_date?}`. El rechazo exige motivo. Si la versión cambió responde 409. Si la acción ya fue decidida, también 409.
3. `APPROVED` → TF crea la tarea (con `ID_Accion_TABI` y bloqueo `LockService`) y confirma con `POST .../ack {task_id, project_id}`. La acción pasa a `PENDING`. Repetir el mismo `task_id` responde 200 y uno distinto responde 409.
4. Avance: `POST .../events {event_type, occurred_at, actor, task_status?, progress_pct?, comment?, evidence_url?}` → 202.

**Mapeo preliminar de estados de tarea TF → acción** (se confirma en la Fase 2d con una instalación real):
- Completada / Completado → `EXECUTED`. El hallazgo pasa a `PENDING_VERIFICATION`.
- Cancelada / Cancelado / Anulada / Anulado → `CANCELLED`.
- Vencida / Atrasada → `OVERDUE`.
- Pendiente → `PENDING`.
- Cualquier otro estado → `IN_PROGRESS`.
- Los estados terminales no retroceden.

## 4. Adaptador ThinksFlow (`adapters/thinksflow/tabiSincronizar.gs`, Fase 2d)
Archivo Apps Script que se agrega al proyecto de la instalación TF. No modifica archivos de ThinksFlow; reutiliza `crearTarea()` (validaciones, permisos por proyecto, WBS y `LockService` de TF).

- **Menú "TABI"** en la planilla: Sincronizar ahora · Aprobar / Rechazar acción seleccionada · Configurar llave · Elegir proyecto destino · Activar sincronización cada 15 min · Ver estado.
- **Hoja `TABI_Acciones`** (la crea el adaptador): una fila por acción, con versión, estado TABI, responsable, fecha compromiso, `ID_Tarea`, `ID_PoI`, último estado/avance informado y último error.
- **Propiedades del script:** `TABI_BASE_URL`, `TABI_KEY_ID`, `TABI_SECRET` (se ingresa por el menú; nunca se muestra), `TABI_TF_ID_POI`, `TABI_CURSOR`.
- **Una acción aprobada = una tarea:** `ScriptLock` + `ID_Tarea` guardado en `TABI_Acciones` antes del ack + marca `TABI:<action_id>` en `Observaciones` de la tarea (recupera el vínculo si una ejecución se corta entre crear y registrar). El ack usa una `Idempotency-Key` determinista.
- **Eventos:** en cada sincronización compara `Estado`/`Avance_Porcentaje` de la tarea con lo último informado y envía `STATUS_CHANGED` o `PROGRESS_UPDATED` (clave de idempotencia determinista por estado+avance). Una tarea con `Activo = No` se informa como `Cancelada`.
- **Estados reales de TF** (`TAREAS_ESTADOS` en `tareas.gs`): Pendiente, Asignada, En ejecución, En revisión, Completada, Bloqueada, Postergada, Cancelada. Con el mapeo del servidor: Pendiente → `PENDING`; Completada → `EXECUTED`; Cancelada → `CANCELLED`; las demás → `IN_PROGRESS`. TF **no** tiene estado "Vencida": `OVERDUE` lo calcula TABI con `due_date` (ver punto 8 de la prueba).
- **Limitación conocida:** la creación de tareas desde el activador de 15 min depende de que `Session.getActiveUser()` identifique al dueño; la vía garantizada es aprobar desde el menú (crea la tarea en el acto).
- Firma verificada contra el vector de la sección 2 (`tabiProbarFirma()`).

### Prueba de ciclo completo (2026-12-09, instalación TF de prueba, empresa `demo-cl`)
Llave `tk_8mny5ikdd5i0` (scope `tf.actions`; la anterior `tk_x9fskrls92uf` quedó revocada sin uso). Proyecto TF `POI-0001`.
1. Sincronizar: 17 acciones recibidas (10 PROPOSED, 7 CANCELLED), 0 tareas.
2. Aprobar 1 acción (ESCALAR_A_GERENCIA, ALTA) desde el menú → `TAR-000001` creada y ack → acción `PENDING` v3, hallazgo `IN_PROGRESS`.
3. Sincronizar de nuevo: **0 tareas creadas** (sin duplicado); evento "Pendiente".
4. Tarea En ejecución 50 % → `STATUS_CHANGED` → acción `IN_PROGRESS` v4.
5. Tarea Completada 100 % → acción `EXECUTED` v5, hallazgo `PENDING_VERIFICATION`.
Criterio de aceptación cumplido: una acción aprobada creó exactamente una tarea. Mapeo confirmado para Pendiente, En ejecución y Completada.
6. Rechazo desde el menú: sin motivo se bloquea; con motivo → acción `REJECTED` v2, `approvals` con motivo y usuario; el hallazgo sigue `OPEN`.
7. Activador de 15 min: consultas firmadas automáticas a las 01:20:21 y 01:35:20 UTC (200 OK), sin intervención.
8. `OVERDUE`: lo calcula TABI (`tabi/agents/overdue.py`). El worker marca vencidas las acciones `PENDING`/`IN_PROGRESS` con `due_date` anterior a hoy (zona horaria de la empresa) para las empresas de `TABI_TENANTS` y de `TABI_SM360_TOKENS`; deja evento `action.overdue`, evento de dominio y auditoría (`system:overdue`). Un evento TF no terminal mantiene `OVERDUE`; Completada/Cancelada cierran. En la VM: `TABI_TENANTS=demo-cl`. Cubierto por pruebas (101/101).
**Fase 2d cerrada.**
