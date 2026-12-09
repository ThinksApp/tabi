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
