# Informe ejecutivo (Fase 3b) — diseño

**Estado:** aprobado por Francisco el 2026-12-11, con la opción A (ThinksFlow). Implementado y con 133/133 pruebas pasando. Desplegado el 2026-12-11: migración 0006 aplicada, con respaldo previo en B2, y permiso `reports.read` agregado a `tk_8mny5ikdd5i0`. El worker generó el primer informe de `demo-cl` (semana del 30-11 al 06-12, versión 1).

**Implementación:**
- **Código:** `src/tabi/reports/weekly.py` y la migración 0006 (`tabi.reports`, con RLS; el worker solo puede insertar y la API solo puede leer).
- **Endpoint:** `GET /v1/tf/reports/latest[?include_html=true]`.
- **Comandos:**
  - `tabi-admin report --tenant X [--period AAAA-MM-DD] [--out archivo.html]`;
  - `tabi-admin add-scope --key-id tk_… --scope reports.read`.
- **Adaptador TF v0.2.0:** menú **TABI → Ver informe semanal**. Escribe las cifras en la hoja `TABI_Informe` y abre el HTML en una ventana.
- **Si el worker estuvo detenido el lunes,** genera el informe apenas vuelva, durante esa misma semana.
- **Sin token de SM360 programado** (por ejemplo, `demo-cl`), el informe se genera igual, pero con la cartera marcada "no disponible".

## 1. Objetivo
Un resumen **semanal por empresa** para la gerencia. Responde cuatro preguntas:
1. ¿Cómo está la cobranza?
2. ¿Qué detectó TABI?
3. ¿Qué se está haciendo?
4. ¿Qué resultado **comprobado** dio?

Es la pieza que muestra el valor de TABI al cliente.

**Reglas:**
- **Cifras deterministas.** Todas salen de consultas a la base de TABI y a la Metrics API de SM360, que ya existen. La IA no calcula nada: en la Fase 3c solo redactará el texto, sobre cifras ya fijadas, con un control que rechaza cualquier número que no esté en los datos (`llm_calls.outcome = numbers_mismatch`, que ya existe).
- **Tres tipos de impacto, nunca mezclados:**
  - **verificado**: lo confirmado por el motor de verificación (ADR-011);
  - **estimado**: lo esperado según las tasas de recuperación;
  - **potencial**: el saldo en juego.

  El titular del informe es siempre el **verificado**.
- **Sin envíos externos automáticos.** Enviar un informe por correo es una comunicación externa y, por el brief, requiere aprobación humana. En el MVP el informe queda disponible, pero no se envía solo.

## 2. Contenido
| Sección | Qué muestra | Fuente |
|---|---|---|
| Encabezado | Empresa, período (lunes a domingo), fecha y frescura de los datos | `freshness` de SM360 |
| Cartera | Saldo vencido total y porcentaje vencido, al cierre del período y su variación frente al inicio; tramo de más de 60 días | `open-items` (totales) con `as_of` al inicio y al cierre |
| Resultado comprobado | Impacto verificado del período y acumulado; verificaciones por resultado (resuelto, parcial, persiste, no verificable) | `tabi.verifications` |
| Hallazgos | Abiertos por severidad; nuevos y cerrados en el período; recurrentes | `tabi.findings` |
| Acciones | Esperando decisión, en curso, **vencidas** (con responsable y días de atraso), ejecutadas y rechazadas en el período | `tabi.actions` y `action_events` |
| Prioridades | Los 5 hallazgos abiertos de mayor prioridad, con su acción y estado | `tabi.findings` y `tabi.actions` |
| Requiere atención humana | Hallazgos `NOT_VERIFIABLE` con su motivo; datos no confiables (COB-D); acciones vencidas por más de 7 días | Igual que las anteriores |

## 3. Cómo se genera
- **Cuándo:** el worker lo genera cada **lunes a las 08:00** (hora de la empresa) sobre la semana anterior. También se puede generar a pedido: `tabi-admin report --tenant X [--period AAAA-MM-DD]`.
- **Idempotencia:** un informe por empresa y período (índice único). Regenerarlo crea una **versión nueva**; las anteriores se conservan.
- **Qué se guarda** en la tabla nueva `tabi.reports` (migración 0006, con RLS como todas):
  - las cifras en JSON canónico, con su huella SHA-256;
  - el informe en **HTML autocontenido**, imprimible a PDF desde el navegador;
  - la fecha de los datos y la versión.
- **Texto:** en la Fase 3b, plantillas fijas en español ("El saldo vencido bajó 12 % en la semana…"). En la Fase 3c se agrega la IA, solo como redactora y con esas plantillas como respaldo si falla.
- **Respeta** el interruptor general y la suspensión del agente. Queda en `audit_log` como `report.generated`.

## 4. Dónde se ve (decisión pendiente)
| Opción | Cómo | Ventaja | Costo |
|---|---|---|---|
| **A. ThinksFlow** (recomendada) | Una hoja `TABI_Informe` en la planilla, con las cifras y un enlace al HTML. El adaptador lo trae con la misma llave firmada (nuevo permiso `reports.read`) | Usa la integración que ya funciona; la gerencia lo ve donde ya trabaja; ningún canal externo nuevo | Un endpoint firmado más y una función en el adaptador |
| B. Correo semanal | TABI envía el HTML a una lista aprobada | Llega solo | Proveedor de correo, dominio y reputación de envío, lista de destinatarios aprobada: más trabajo y riesgo |
| C. Solo archivo | Se descarga con el comando y se comparte a mano | Cero desarrollo extra | Manual; no escala |

## 5. Pruebas previstas
- **Cifras:**
  - coinciden con consultas independientes sobre datos sintéticos conocidos;
  - el impacto verificado nunca incluye el estimado.
- **Períodos:**
  - los bordes de la semana se calculan en hora de Chile;
  - un hallazgo cerrado el domingo a las 23:59 cuenta en esa semana.
- **Idempotencia:** repetir no duplica, y regenerar crea la versión 2.
- **Aislamiento:**
  - una empresa no ve informes de otra (RLS);
  - con la opción A, una llave de ThinksFlow solo trae los informes de su empresa.
- **Datos viejos:** el informe se genera igual, pero marcado "datos no confiables", y sus cifras de cartera no se presentan como actuales.
- **Interruptor general:** no se genera nada.

## 6. Fuera de alcance (Fase 3b)
- Redacción con IA (Fase 3c).
- Envío por correo (opción B, si se elige más adelante).
- Gráficos interactivos. El HTML usa tablas y barras simples, sin librerías externas.
