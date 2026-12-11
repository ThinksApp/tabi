# Pasarela de IA (Fase 3c) — diseño

**Estado:** aprobado por Francisco el 2026-12-11 (`gpt-6.1-terra`, tope de USD 10 al mes por empresa). Implementado y con 151/151 pruebas pasando, todas con un proveedor simulado. Desplegado el 2026-12-11 con la IA **apagada** (migración 0007 aplicada, respaldo previo en B2). Llave cargada solo en el worker (IA sigue apagada por defecto).

**Prueba real (2026-12-11, autorizada por Francisco):** informe de demo-cl, semana 2026-11-30.
- Intento 1 (versión 2): dos llamadas con `error` y costo 0; la cuenta aún no tenía crédito cargado. Se usó la plantilla, como corresponde.
- Intento 2 (versión 3), tras cargar crédito: `ok`, 455 tokens de entrada y 226 de salida, USD 0,001585, 4,4 s. Las 4 frases pasaron el control de cifras y coinciden con las cifras del informe (2 críticos, 1 alta, 17 abiertos, 8 esperando decisión, $141.190.000 potencial). No se envió ningún nombre.
- Pendiente: encender la IA de forma permanente (`TABI_AI_ENABLED=on`), con autorización aparte.

**Implementación:**
- **Código:** `src/tabi/ai/` (`provider.py`, `guard.py`, `writer.py`) y la migración 0007 (índice de `llm_calls`).
- **Acciones:** el motor crea la acción con la plantilla y, después del commit, la IA reescribe el título y la descripción. El texto original queda en `payload.template_text`, `payload.generated_by` cambia a `llm:…` y la versión sube en 1. Solo se reescribe si la acción aún no llegó a ThinksFlow (`external_task_id` vacío).
- **Informe:** `figures.narrative` guarda `{sentences, generated_by}`, que entra en la huella de las cifras, y el HTML indica si el resumen lo redactó la IA.
- **Configuración:** `TABI_AI_ENABLED` (por defecto `off`), `TABI_AI_MODEL` y `OPENAI_API_KEY`, solo en el worker.

## 1. Objetivo y límites
La IA **solo redacta**, sobre hechos que TABI ya calculó. Nunca calcula cifras, no tiene herramientas, no decide acciones ni aprobaciones, y no ve datos personales. Si falla, se agota el presupuesto o se activa el interruptor, TABI sigue funcionando igual con las plantillas actuales (ADR-007).

**Dónde se usa:**

| Uso | Entrada | Salida (esquema estricto) | Hoy, sin IA |
|---|---|---|---|
| **Texto de una acción propuesta** | Hechos del hallazgo seudonimizados: regla, severidad, montos, documentos, tramos, atraso y tendencia; la plantilla de acción **ya elegida por las reglas** | `titulo`, `justificacion`, `posibles_causas[] {texto, tipo: hipotesis\|evidencia, evidencia_ref}`, `confianza ∈ {baja, media, alta}` | `title` y `description` de plantilla (`cobranzas.action_for`) |
| **Resumen del informe semanal** | Las cifras del informe (`figures`), seudonimizadas | `resumen[]`: 3 a 5 frases para la gerencia | `weekly.headline` |

**La IA no elige la acción.** Es un ajuste respecto de docs/02 §6.2, que permitía elegir del catálogo. Las reglas siguen eligiendo la plantilla y la IA solo explica. Así, el texto puede variar, pero la decisión es siempre determinista y verificable. Si más adelante se quiere que la IA sugiera una alternativa, se mostraría como sugerencia y nunca cambiaría la acción.

## 2. Proveedor (verificado el 2026-12-11 en la documentación oficial)
**Modelo recomendado:** `gpt-6.1-terra`.
- Precio: USD 1,00 por millón de tokens de entrada y USD 5,00 por millón de salida; la entrada en caché cuesta USD 0,05.
- Soporta salidas con esquema estricto (`text.format` = `json_schema`, `strict: true`) en la Responses API.

**Alternativa económica:** `gpt-6-luna`, a USD 0,10 la entrada y USD 0,50 la salida. Redacta peor en español formal.

Fuente: https://developers.openai.com/api/docs/pricing.

**Costo estimado por empresa:** unas 10 acciones redactadas al día, más el informe semanal.
- Por acción: alrededor de 1.500 tokens de entrada y 400 de salida.
- Con `terra`: menos de **USD 1,5 al mes** por empresa.
- Con `luna`: alrededor de USD 0,15 al mes.

**Datos y retención** (https://developers.openai.com/api/docs/guides/your-data):
- **Entrenamiento:** los datos enviados por la API no se usan para entrenar modelos, salvo que uno lo autorice expresamente.
- **Registros de abuso:** OpenAI guarda hasta 30 días los registros de monitoreo de abuso.
- **`store`:** la Responses API guarda el estado de la aplicación salvo que se envíe `store: false`. TABI **siempre** enviará `store: false`.
- **Retención cero (ZDR):** existe, pero requiere aprobación de ventas de OpenAI. **No es necesaria**, porque solo se envían datos seudonimizados. Puede pedirse si un cliente lo exige por contrato.

## 3. Seudonimización
Antes de llamar al proveedor:
- **Clientes:** el nombre y el código se reemplazan por `CLIENTE_01`, `CLIENTE_02`… La tabla de equivalencias es por llamada, vive solo en memoria y nunca se envía ni se guarda.
- **Personas:** nunca salen responsables, correos ni RUT.
- **Lo que sí sale:** montos, días, porcentajes, tramos, la regla y la plantilla de acción. Son datos de negocio sin identificar a nadie.
- **Al volver:** se valida la respuesta y recién entonces se restituyen los nombres en el texto, dentro de TABI.

## 4. Validación de la respuesta
1. **Esquema estricto:** cualquier respuesta que no cumpla el esquema se rechaza (`schema_invalid`).
2. **Control de cifras:** se extraen todos los números del texto, en formato chileno o internacional, y cada uno debe existir en los hechos enviados (redondeos al mostrar incluidos). Si aparece uno inventado, se rechaza (`numbers_mismatch`).
3. **Seudónimos:** solo pueden aparecer los que se enviaron. Un `CLIENTE_99` desconocido invalida la respuesta.
4. **Largo:** cada campo tiene un máximo de caracteres.

Se hace **un reintento**. Si vuelve a fallar, se usa la plantilla y se registra el motivo.

## 5. Presupuesto, interruptores y registro
- **Tope mensual en USD por empresa:** `rule_params.ai.monthly_budget_usd`, con valor por defecto de USD 10. Antes de cada llamada se suma el costo del mes en `tabi.llm_calls` más el máximo posible de la llamada. Si se pasaría del tope, va directo a la plantilla (`budget_exceeded`).
- **Interruptores:**
  - `TABI_AI_ENABLED` (apagado por defecto) y el interruptor general;
  - por empresa, `rule_params.ai.enabled`.
- **Registro:** cada llamada queda en `tabi.llm_calls`, tabla que ya existe, con:
  - modelo, propósito, tokens, costo, latencia y resultado;
  - la huella del prompt.

  **Nunca** se guarda el texto enviado ni el recibido.
- **Trazabilidad visible:** la acción y el informe indican si el texto lo redactó la IA (`generated_by: "llm:gpt-6.1-terra"`) o una plantilla. En ThinksFlow, la descripción de la tarea lo dice al final.
- **Llave de OpenAI:** solo el worker la tiene (`OPENAI_API_KEY` en `/opt/tabi/.env`); la API no la conoce. Viaja al servidor por el portapapeles, igual que la de Backblaze, y nunca aparece en el chat.

## 6. Cambios técnicos
- **Pasarela:** `src/tabi/ai/` con:
  - la interfaz `LLMProvider` y su implementación `OpenAIProvider`, que llama a la Responses API por HTTPS, sin SDK nuevo;
  - el seudonimizador;
  - el validador de cifras.
- **Acciones:** en `engine.py`, al proponer una acción se intenta la redacción y, si falla, se usa la plantilla. La redacción ocurre **fuera** de la transacción, para no bloquear la base mientras se espera al proveedor.
- **Informe:** en `weekly.py`, el resumen redactado por la IA se guarda en `figures.narrative`, junto a su origen.
- **Migración 0007:** ninguna tabla nueva, porque `llm_calls` ya existe. Solo un índice por empresa y mes para sumar el gasto.

## 7. Pruebas previstas (con un proveedor simulado; sin llamar a OpenAI)
- **Seudonimización:** ningún nombre, código de cliente ni correo llega al proveedor. Se inspecciona la solicitud capturada.
- **Control de cifras:** un número inventado se rechaza y se reintenta; un segundo fallo usa la plantilla. Los formatos válidos se aceptan: `$12.250.000`, `12,3 %` y `12.250.000`.
- **Esquema y seudónimos:** un esquema inválido y un seudónimo desconocido se rechazan.
- **Presupuesto:** al tope se usa la plantilla sin llamar al proveedor.
- **Interruptores:** con la IA apagada, o con el interruptor general, no hay llamadas.
- **Registro:** `llm_calls` se escribe en cada intento con su resultado y costo, sin el contenido.
- **Prueba real única:** con la llave real, una sola llamada sobre datos de la demo, aprobada antes por Francisco.

## 8. Fuera de alcance (Fase 3c)
- Que la IA elija la acción o hable con clientes finales.
- Correos al cliente final: siguen prohibidos en el MVP.
- Retención cero (ZDR) y otros proveedores. La interfaz ya permite agregarlos.
