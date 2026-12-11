/**
 * TABI · Adaptador ThinksFlow (Fase 2d). Archivo agregado por TABI; no forma parte del ThinksFlow original.
 *
 * Qué hace (ADR-004: TF consulta a TABI; TABI nunca llama a TF):
 *  1. Trae las acciones nuevas o modificadas (GET /v1/tf/actions, firmado HMAC) a la hoja TABI_Acciones.
 *  2. Una persona aprueba o rechaza desde el menú "TABI" de la planilla (POST .../decision).
 *  3. Cada acción APPROVED crea EXACTAMENTE UNA tarea con crearTarea() de ThinksFlow y se confirma (POST .../ack).
 *  4. Los cambios de estado y avance de esas tareas se informan a TABI (POST .../events).
 *
 * Idempotencia de la tarea: LockService (ScriptLock) + ID_Tarea guardado en TABI_Acciones
 * + marca "TABI:<action_id>" en Observaciones de la tarea (permite recuperar si una ejecución se corta).
 *
 * Propiedades del script (Configuración del proyecto → Propiedades):
 *  TABI_BASE_URL   https://tabi.thinksapp.cl (predeterminado)
 *  TABI_KEY_ID     tk_xxxxxxxxxxxx    (menú TABI → Configurar llave)
 *  TABI_SECRET     secreto de la llave (menú TABI → Configurar llave; nunca se muestra)
 *  TABI_TF_ID_POI  proyecto ThinksFlow donde se crean las tareas (menú TABI → Elegir proyecto)
 *  TABI_CURSOR     posición del feed (la mantiene el adaptador)
 */

var TABI_ADAPTADOR = Object.freeze({
  version: '0.2.0',
  hoja: 'TABI_Acciones',
  baseUrlPredeterminada: 'https://tabi.thinksapp.cl',
  limiteFeed: 50,
  paginasMaximas: 20,
  minutosActivador: 15,
  marcaObservacion: 'TABI:',
  encabezados: [
    'ID_Accion_TABI', 'Version', 'Estado_TABI', 'Prioridad', 'Titulo', 'Descripcion',
    'Responsable', 'Correo_Responsable', 'Fecha_Compromiso', 'Impacto_Estimado', 'Moneda',
    'Plantilla', 'Efecto_Externo', 'Explicacion_URL', 'ID_Tarea', 'ID_PoI',
    'Estado_Tarea_Informado', 'Avance_Informado', 'Ultima_Sincronizacion', 'Ultimo_Error'
  ],
  estadosAbiertosConTarea: ['PENDING', 'DISPATCHED', 'IN_PROGRESS', 'OVERDUE'],
  prioridad: { ALTA: 'Alta', MEDIA: 'Media', BAJA: 'Baja' }
});


/* ------------------------------------------------------------------ */
/* Menú de la planilla                                                 */
/* ------------------------------------------------------------------ */

function onOpen() {
  SpreadsheetApp.getUi().createMenu('TABI')
    .addItem('Sincronizar ahora', 'tabiSincronizarAhora')
    .addSeparator()
    .addItem('Aprobar acción seleccionada', 'tabiAprobarSeleccionada')
    .addItem('Rechazar acción seleccionada', 'tabiRechazarSeleccionada')
    .addSeparator()
    .addItem('Ver informe semanal', 'tabiVerInforme')
    .addSeparator()
    .addItem('Configurar llave de integración', 'tabiConfigurarLlave')
    .addItem('Elegir proyecto destino', 'tabiElegirProyecto')
    .addItem('Activar sincronización cada 15 min', 'tabiInstalarActivador')
    .addItem('Ver estado de la integración', 'tabiVerEstado')
    .addToUi();
}


/* ------------------------------------------------------------------ */
/* Configuración (desde el menú)                                       */
/* ------------------------------------------------------------------ */

function tabiConfigurarLlave() {
  tfExigirEjecucionInterna_('tabiConfigurarLlave', arguments[0]); // SEC-002
  var ui = SpreadsheetApp.getUi();
  var r1 = ui.prompt('TABI · Llave de integración', 'Identificador de la llave (empieza con tk_):', ui.ButtonSet.OK_CANCEL);
  if (r1.getSelectedButton() !== ui.Button.OK) return;
  var keyId = String(r1.getResponseText() || '').trim();
  if (!/^tk_[A-Za-z0-9_-]{6,64}$/.test(keyId)) { ui.alert('Identificador no válido.'); return; }
  var r2 = ui.prompt('TABI · Llave de integración', 'Secreto de la llave (se guarda en las propiedades del script y no se vuelve a mostrar):', ui.ButtonSet.OK_CANCEL);
  if (r2.getSelectedButton() !== ui.Button.OK) return;
  var secreto = String(r2.getResponseText() || '').trim();
  if (secreto.length < 20) { ui.alert('Secreto no válido.'); return; }
  var props = PropertiesService.getScriptProperties();
  props.setProperties({ TABI_KEY_ID: keyId, TABI_SECRET: secreto });
  if (!props.getProperty('TABI_BASE_URL')) props.setProperty('TABI_BASE_URL', TABI_ADAPTADOR.baseUrlPredeterminada);
  ui.alert('Llave guardada (' + keyId + '). Usa "Ver estado de la integración" para probar la conexión.');
}

function tabiElegirProyecto() {
  tfExigirEjecucionInterna_('tabiElegirProyecto', arguments[0]); // SEC-002
  var ui = SpreadsheetApp.getUi();
  var actual = PropertiesService.getScriptProperties().getProperty('TABI_TF_ID_POI') || '(sin definir)';
  var r = ui.prompt('TABI · Proyecto destino', 'ID del proyecto ThinksFlow donde se crearán las tareas (actual: ' + actual + '):', ui.ButtonSet.OK_CANCEL);
  if (r.getSelectedButton() !== ui.Button.OK) return;
  var idPoI = String(r.getResponseText() || '').trim().toUpperCase();
  var hoja = getSS().getSheetByName(CONFIG.HOJAS.POI);
  var ids = hoja && hoja.getLastRow() > 1 ? hoja.getRange(2, 1, hoja.getLastRow() - 1, 1).getDisplayValues().map(function (f) { return String(f[0]).trim().toUpperCase(); }) : [];
  if (ids.indexOf(idPoI) === -1) { ui.alert('No existe el proyecto ' + idPoI + ' en ' + CONFIG.HOJAS.POI + '.'); return; }
  PropertiesService.getScriptProperties().setProperty('TABI_TF_ID_POI', idPoI);
  ui.alert('Proyecto destino: ' + idPoI);
}

function tabiInstalarActivador() {
  tfExigirEjecucionInterna_('tabiInstalarActivador', arguments[0]); // SEC-002
  var existe = ScriptApp.getProjectTriggers().some(function (t) { return t.getHandlerFunction() === 'tabiSincronizarProgramado'; });
  if (!existe) ScriptApp.newTrigger('tabiSincronizarProgramado').timeBased().everyMinutes(TABI_ADAPTADOR.minutosActivador).create();
  tabiAvisar_(existe ? 'La sincronización automática ya estaba activa.' : 'Sincronización automática activada cada ' + TABI_ADAPTADOR.minutosActivador + ' minutos.');
}

function tabiVerEstado() {
  tfExigirEjecucionInterna_('tabiVerEstado', arguments[0]); // SEC-002
  var cfg = tabiConfig_(false);
  var lineas = [
    'Adaptador ' + TABI_ADAPTADOR.version,
    'Servidor: ' + cfg.baseUrl,
    'Llave: ' + (cfg.keyId || '(sin configurar)') + (cfg.secreto ? ' · secreto guardado' : ' · SIN secreto'),
    'Proyecto destino: ' + (cfg.idPoI || '(sin definir)'),
    'Sincronización automática: ' + (ScriptApp.getProjectTriggers().some(function (t) { return t.getHandlerFunction() === 'tabiSincronizarProgramado'; }) ? 'activa' : 'inactiva')
  ];
  if (cfg.keyId && cfg.secreto) {
    var r = tabiPedir_('GET', '/v1/tf/actions?limit=1', null, null);
    lineas.push('Conexión firmada: ' + (r.codigo === 200 ? 'OK' : 'ERROR ' + r.codigo + ' ' + r.texto.slice(0, 120)));
  }
  tabiAvisar_(lineas.join('\n'));
}


/* ------------------------------------------------------------------ */
/* Sincronización                                                      */
/* ------------------------------------------------------------------ */

function tabiSincronizarAhora() {
  tfExigirEjecucionInterna_('tabiSincronizarAhora', arguments[0]); // SEC-002
  var resumen = tabiSincronizar_();
  tabiAvisar_('Sincronización TABI\n' + JSON.stringify(resumen, null, 2));
}

function tabiSincronizarProgramado(e) {
  tfExigirEjecucionInterna_('tabiSincronizarProgramado', e); // SEC-002 (valida el triggerUid)
  tabiSincronizar_();
}

/** Ciclo completo: feed → tareas de acciones aprobadas → eventos. Devuelve un resumen. */
function tabiSincronizar_() {
  var lock = LockService.getScriptLock();
  if (!lock.tryLock(20000)) return { ok: false, mensaje: 'Otra sincronización está en curso.' };
  var resumen = { ok: true, recibidas: 0, actualizadas: 0, tareasCreadas: 0, confirmadas: 0, eventos: 0, errores: [] };
  try {
    var cfg = tabiConfig_(true);
    var tabla = tabiTabla_();

    // 1. Feed paginado; se descartan versiones antiguas.
    var cursor = PropertiesService.getScriptProperties().getProperty('TABI_CURSOR') || '';
    for (var pagina = 0; pagina < TABI_ADAPTADOR.paginasMaximas; pagina++) {
      var ruta = '/v1/tf/actions?limit=' + TABI_ADAPTADOR.limiteFeed + (cursor ? '&cursor=' + encodeURIComponent(cursor) : '');
      var r = tabiPedir_('GET', ruta, null, null);
      if (r.codigo !== 200) throw new Error('Feed TABI respondió ' + r.codigo + ': ' + r.texto.slice(0, 200));
      var datos = JSON.parse(r.texto);
      (datos.items || []).forEach(function (accion) {
        resumen.recibidas++;
        if (tabiGuardarAccion_(tabla, accion)) resumen.actualizadas++;
      });
      cursor = datos.next_cursor || cursor;
      PropertiesService.getScriptProperties().setProperty('TABI_CURSOR', cursor);
      if (!datos.has_more) break;
    }

    // 2. Acciones aprobadas sin tarea confirmada.
    tabla.filas.forEach(function (fila) {
      if (fila.Estado_TABI !== 'APPROVED') return;
      try {
        var res = tabiAsegurarTarea_(tabla, fila, cfg);
        if (res.creada) resumen.tareasCreadas++;
        if (res.confirmada) resumen.confirmadas++;
      } catch (err) {
        tabiAnotarError_(tabla, fila, err);
        resumen.errores.push(fila.ID_Accion_TABI + ': ' + err.message);
      }
    });

    // 3. Estado y avance de las tareas vinculadas.
    var tareas = tabiLeerTareas_();
    tabla.filas.forEach(function (fila) {
      if (!fila.ID_Tarea || TABI_ADAPTADOR.estadosAbiertosConTarea.indexOf(fila.Estado_TABI) === -1) return;
      try {
        if (tabiInformarAvance_(tabla, fila, tareas[fila.ID_Tarea])) resumen.eventos++;
      } catch (err) {
        tabiAnotarError_(tabla, fila, err);
        resumen.errores.push(fila.ID_Accion_TABI + ': ' + err.message);
      }
    });
    if (resumen.errores.length) resumen.ok = false;
    return resumen;
  } finally {
    lock.releaseLock();
  }
}


/* ------------------------------------------------------------------ */
/* Decisión humana                                                     */
/* ------------------------------------------------------------------ */

function tabiAprobarSeleccionada() {
  tfExigirEjecucionInterna_('tabiAprobarSeleccionada', arguments[0]); // SEC-002
  tabiDecidir_('APPROVE');
}

function tabiRechazarSeleccionada() {
  tfExigirEjecucionInterna_('tabiRechazarSeleccionada', arguments[0]); // SEC-002
  tabiDecidir_('REJECT');
}

function tabiDecidir_(decision) {
  var ui = SpreadsheetApp.getUi();
  var hoja = SpreadsheetApp.getActiveSheet();
  if (hoja.getName() !== TABI_ADAPTADOR.hoja) { ui.alert('Selecciona una fila de la hoja ' + TABI_ADAPTADOR.hoja + '.'); return; }
  var nFila = hoja.getActiveRange().getRow();
  if (nFila < 2) { ui.alert('Selecciona la fila de una acción.'); return; }

  var lock = LockService.getScriptLock();
  if (!lock.tryLock(20000)) { ui.alert('Hay una sincronización en curso. Intenta en un momento.'); return; }
  try {
    var cfg = tabiConfig_(true);
    var tabla = tabiTabla_();
    var fila = tabla.filas[nFila - 2];
    if (!fila || !fila.ID_Accion_TABI) { ui.alert('La fila seleccionada no tiene una acción TABI.'); return; }
    if (fila.Estado_TABI !== 'PROPOSED') { ui.alert('Esta acción ya no está pendiente de decisión (estado ' + fila.Estado_TABI + ').'); return; }

    var texto = '"' + fila.Titulo + '"\nResponsable: ' + fila.Responsable + ' <' + fila.Correo_Responsable + '>\nFecha compromiso: ' + fila.Fecha_Compromiso +
      (String(fila.Efecto_Externo) === 'Sí' ? '\n\nATENCIÓN: implica contacto con terceros.' : '');
    var cuerpo = { decision: decision, decided_by: tabiCorreoActual_(), expected_version: Number(fila.Version) };
    if (decision === 'REJECT') {
      var r = ui.prompt('Rechazar acción', texto + '\n\nMotivo del rechazo (obligatorio):', ui.ButtonSet.OK_CANCEL);
      if (r.getSelectedButton() !== ui.Button.OK) return;
      var motivo = String(r.getResponseText() || '').trim();
      if (!motivo) { ui.alert('El rechazo exige un motivo.'); return; }
      cuerpo.reason = motivo.slice(0, 500);
    } else if (ui.alert('Aprobar acción', texto + '\n\nSe creará una tarea en el proyecto ' + cfg.idPoI + '. ¿Aprobar?', ui.ButtonSet.YES_NO) !== ui.Button.YES) {
      return;
    }

    var resp = tabiPedir_('POST', '/v1/tf/actions/' + fila.ID_Accion_TABI + '/decision', cuerpo, Utilities.getUuid());
    if (resp.codigo === 409) { ui.alert('La acción cambió en TABI o ya fue decidida. Sincroniza y vuelve a intentarlo.\n' + resp.texto.slice(0, 200)); return; }
    if (resp.codigo !== 200) throw new Error('TABI respondió ' + resp.codigo + ': ' + resp.texto.slice(0, 200));
    tabiGuardarAccion_(tabla, JSON.parse(resp.texto));
    fila = tabla.filas[nFila - 2];

    var mensaje = decision === 'REJECT' ? 'Acción rechazada.' : 'Acción aprobada.';
    if (fila.Estado_TABI === 'APPROVED') {
      var res = tabiAsegurarTarea_(tabla, fila, cfg);
      mensaje += ' Tarea ' + fila.ID_Tarea + (res.creada ? ' creada' : ' ya existía') + (res.confirmada ? ' y confirmada a TABI.' : '.');
    }
    ui.alert(mensaje);
  } finally {
    lock.releaseLock();
  }
}


/* ------------------------------------------------------------------ */
/* Tarea ThinksFlow (exactamente una por acción)                       */
/* ------------------------------------------------------------------ */

/** Requiere el ScriptLock tomado. Crea la tarea si falta y confirma (ack) a TABI. */
function tabiAsegurarTarea_(tabla, fila, cfg) {
  var res = { creada: false, confirmada: false };
  if (!fila.ID_Tarea) {
    var existente = tabiBuscarTareaPorMarca_(fila.ID_Accion_TABI);
    if (existente) {
      fila.ID_Tarea = existente.idTarea;
      fila.ID_PoI = existente.idPoI;
    } else {
      if (!cfg.idPoI) throw new Error('Falta el proyecto destino (menú TABI → Elegir proyecto destino).');
      var vence = tabiFecha_(fila.Fecha_Compromiso);
      var creada = crearTarea({
        ID_PoI: cfg.idPoI,
        ID_Padre_Ubicacion: '',
        Posicion_Ubicacion: '',
        Tipo_Elemento: 'Tarea',
        Tarea: String(fila.Titulo).slice(0, 150),
        Descripción: String(fila.Descripcion || ''),
        Responsable: fila.Responsable,
        Correo_Responsable: fila.Correo_Responsable,
        Fecha_Inicio_Plan: tabiHoy_(),
        Fecha_Termino_Plan: vence,
        Fecha_Limite: vence,
        Estado: 'Pendiente',
        Prioridad: TABI_ADAPTADOR.prioridad[fila.Prioridad] || 'Media',
        Observaciones: TABI_ADAPTADOR.marcaObservacion + fila.ID_Accion_TABI + ' · ' + (fila.Explicacion_URL || '')
      });
      if (!creada || creada.ok !== true || !creada.idTarea) throw new Error('ThinksFlow no confirmó la creación de la tarea.');
      fila.ID_Tarea = creada.idTarea;
      fila.ID_PoI = cfg.idPoI;
      res.creada = true;
    }
    fila.Ultimo_Error = '';
    tabiEscribirFila_(tabla, fila);
    SpreadsheetApp.flush();   // el vínculo queda guardado antes de llamar a TABI
  }

  var ack = tabiPedir_('POST', '/v1/tf/actions/' + fila.ID_Accion_TABI + '/ack',
    { task_id: fila.ID_Tarea, project_id: fila.ID_PoI },
    tabiUuidDeterminista_('ack|' + fila.ID_Accion_TABI + '|' + fila.ID_Tarea));
  if (ack.codigo !== 200) throw new Error('ack respondió ' + ack.codigo + ': ' + ack.texto.slice(0, 200));
  tabiGuardarAccion_(tabla, JSON.parse(ack.texto));
  res.confirmada = true;
  return res;
}

function tabiBuscarTareaPorMarca_(idAccion) {
  var hoja = getSS().getSheetByName(CONFIG.HOJAS.TAREAS);
  if (!hoja || hoja.getLastRow() < 2) return null;
  var cab = hoja.getRange(1, 1, 1, hoja.getLastColumn()).getValues()[0].map(String);
  var iId = cab.indexOf('ID_Tarea'), iPoI = cab.indexOf('ID_PoI'), iObs = cab.indexOf('Observaciones');
  var marca = TABI_ADAPTADOR.marcaObservacion + idAccion;
  var datos = hoja.getRange(2, 1, hoja.getLastRow() - 1, cab.length).getValues();
  for (var i = 0; i < datos.length; i++) {
    if (String(datos[i][iObs]).indexOf(marca) !== -1) return { idTarea: String(datos[i][iId]), idPoI: String(datos[i][iPoI]) };
  }
  return null;
}

/** Mapa ID_Tarea → {estado, avance, actor} de la hoja Tareas. */
function tabiLeerTareas_() {
  var hoja = getSS().getSheetByName(CONFIG.HOJAS.TAREAS);
  var mapa = {};
  if (!hoja || hoja.getLastRow() < 2) return mapa;
  var cab = hoja.getRange(1, 1, 1, hoja.getLastColumn()).getValues()[0].map(String);
  var iId = cab.indexOf('ID_Tarea'), iEst = cab.indexOf('Estado'), iAv = cab.indexOf('Avance_Porcentaje'),
    iAct = cab.indexOf('Actualizado_Por'), iActivo = cab.indexOf('Activo');
  hoja.getRange(2, 1, hoja.getLastRow() - 1, cab.length).getValues().forEach(function (f) {
    var id = String(f[iId] || '').trim();
    if (!id) return;
    mapa[id] = { estado: String(f[iEst] || '').trim(), avance: Number(f[iAv]) || 0,
      actor: String(f[iAct] || '').trim(), activo: String(f[iActivo] || '').trim() };
  });
  return mapa;
}

/** Informa a TABI un cambio de estado o de avance de la tarea. Devuelve true si envió un evento. */
function tabiInformarAvance_(tabla, fila, tarea) {
  if (!tarea) return false;
  var estado = tarea.activo === 'No' ? 'Cancelada' : tarea.estado;
  var avance = Math.max(0, Math.min(100, tarea.avance));
  var cambioEstado = estado !== String(fila.Estado_Tarea_Informado || '');
  var cambioAvance = String(avance) !== String(fila.Avance_Informado === '' ? '' : Number(fila.Avance_Informado));
  if (!cambioEstado && !cambioAvance) return false;

  var actor = /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(tarea.actor) ? tarea.actor : tabiCorreoActual_();
  var cuerpo = { event_type: cambioEstado ? 'STATUS_CHANGED' : 'PROGRESS_UPDATED', occurred_at: new Date().toISOString(),
    actor: actor, task_status: estado, progress_pct: avance };
  var r = tabiPedir_('POST', '/v1/tf/actions/' + fila.ID_Accion_TABI + '/events', cuerpo,
    tabiUuidDeterminista_('evt|' + fila.ID_Accion_TABI + '|' + estado + '|' + avance));
  if (r.codigo !== 202 && r.codigo !== 200) throw new Error('events respondió ' + r.codigo + ': ' + r.texto.slice(0, 200));
  fila.Estado_Tarea_Informado = estado;
  fila.Avance_Informado = avance;
  fila.Ultimo_Error = '';
  tabiEscribirFila_(tabla, fila);
  return true;
}


/* ------------------------------------------------------------------ */
/* Hoja TABI_Acciones                                                  */
/* ------------------------------------------------------------------ */

function tabiTabla_() {
  var ss = getSS();
  var hoja = ss.getSheetByName(TABI_ADAPTADOR.hoja);
  var enc = TABI_ADAPTADOR.encabezados;
  if (!hoja) {
    hoja = ss.insertSheet(TABI_ADAPTADOR.hoja);
    hoja.getRange(1, 1, 1, enc.length).setValues([enc]).setFontWeight('bold').setBackground('#1f3864').setFontColor('#ffffff');
    hoja.setFrozenRows(1);
  }
  var cab = hoja.getRange(1, 1, 1, enc.length).getValues()[0].map(String);
  if (cab.join('|') !== enc.join('|')) throw new Error('La hoja ' + TABI_ADAPTADOR.hoja + ' no tiene los encabezados esperados.');
  var filas = hoja.getLastRow() > 1
    ? hoja.getRange(2, 1, hoja.getLastRow() - 1, enc.length).getDisplayValues().map(function (v, i) {
        var o = { _fila: i + 2 };
        enc.forEach(function (h, j) { o[h] = v[j]; });
        return o;
      })
    : [];
  var indice = {};
  filas.forEach(function (f) { if (f.ID_Accion_TABI) indice[f.ID_Accion_TABI] = f; });
  return { hoja: hoja, filas: filas, indice: indice };
}

/** Inserta o actualiza la acción si su versión es más nueva. Devuelve true si escribió. */
function tabiGuardarAccion_(tabla, a) {
  if (!a || !a.action_id) return false;
  var fila = tabla.indice[a.action_id];
  if (fila && Number(fila.Version) >= Number(a.version)) return false;
  if (!fila) {
    fila = { _fila: tabla.hoja.getLastRow() + 1, ID_Accion_TABI: a.action_id, ID_Tarea: '', ID_PoI: '',
      Estado_Tarea_Informado: '', Avance_Informado: '' };
    tabla.filas.push(fila);
    tabla.indice[a.action_id] = fila;
  }
  var ref = a.external_ref || {};
  fila.Version = a.version;
  fila.Estado_TABI = a.status;
  fila.Prioridad = a.priority;
  fila.Titulo = a.title;
  fila.Descripcion = a.description;
  fila.Responsable = (a.owner || {}).name || '';
  fila.Correo_Responsable = (a.owner || {}).email || '';
  fila.Fecha_Compromiso = a.due_date || '';
  fila.Impacto_Estimado = (a.impact || {}).estimated;
  fila.Moneda = (a.impact || {}).currency || '';
  fila.Plantilla = a.action_template;
  fila.Efecto_Externo = a.external_effect ? 'Sí' : 'No';
  fila.Explicacion_URL = (a.links || {}).finding_explain_url || '';
  if (ref.task_id && !fila.ID_Tarea) { fila.ID_Tarea = ref.task_id; fila.ID_PoI = ref.project_id || ''; }
  fila.Ultimo_Error = '';
  tabiEscribirFila_(tabla, fila);
  return true;
}

function tabiEscribirFila_(tabla, fila) {
  fila.Ultima_Sincronizacion = Utilities.formatDate(new Date(), Session.getScriptTimeZone(), 'yyyy-MM-dd HH:mm:ss');
  var valores = TABI_ADAPTADOR.encabezados.map(function (h) {
    var v = fila[h];
    if (v === undefined || v === null) return '';
    // Evita que Sheets interprete texto como fórmula.
    return (typeof v === 'string' && /^[=+\-@]/.test(v)) ? "'" + v : v;
  });
  tabla.hoja.getRange(fila._fila, 1, 1, valores.length).setValues([valores]);
  // Formato texto para fecha y versión, para leer siempre el mismo valor.
  tabla.hoja.getRange(fila._fila, TABI_ADAPTADOR.encabezados.indexOf('Fecha_Compromiso') + 1).setNumberFormat('@').setValue(fila.Fecha_Compromiso || '');
}

function tabiAnotarError_(tabla, fila, err) {
  fila.Ultimo_Error = String(err && err.message || err).slice(0, 300);
  try { tabiEscribirFila_(tabla, fila); } catch (e) {}
}


/* ------------------------------------------------------------------ */
/* Cliente HTTP firmado (docs/05-api-thinksflow.md)                    */
/* ------------------------------------------------------------------ */

function tabiConfig_(exigir) {
  var p = PropertiesService.getScriptProperties();
  var cfg = {
    baseUrl: (p.getProperty('TABI_BASE_URL') || TABI_ADAPTADOR.baseUrlPredeterminada).replace(/\/+$/, ''),
    keyId: p.getProperty('TABI_KEY_ID') || '',
    secreto: p.getProperty('TABI_SECRET') || '',
    idPoI: p.getProperty('TABI_TF_ID_POI') || ''
  };
  if (exigir && (!cfg.keyId || !cfg.secreto)) throw new Error('Falta la llave de integración (menú TABI → Configurar llave de integración).');
  if (!/^https:\/\//.test(cfg.baseUrl)) throw new Error('TABI_BASE_URL debe usar https.');
  return cfg;
}

/**
 * Llama a la API firmada. rutaConQuery es exactamente lo que va después del dominio.
 * Un POST lleva Idempotency-Key; el reintento ante fallas de red reutiliza la misma clave y firma nuevos nonce/timestamp.
 */
function tabiPedir_(metodo, rutaConQuery, cuerpoObj, claveIdempotencia) {
  var cfg = tabiConfig_(true);
  var cuerpo = cuerpoObj ? JSON.stringify(cuerpoObj) : '';
  var ultimoError = null;
  for (var intento = 0; intento < 3; intento++) {
    var ts = String(Math.floor(Date.now() / 1000));
    var nonce = tabiHex_(Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, Utilities.getUuid() + ts + Math.random()));
    var cabeceras = {
      'X-TABI-Key-Id': cfg.keyId,
      'X-TABI-Timestamp': ts,
      'X-TABI-Nonce': nonce,
      'X-TABI-Signature': tabiFirmar_(cfg.secreto, metodo, rutaConQuery, ts, nonce, cuerpo)
    };
    if (claveIdempotencia) cabeceras['Idempotency-Key'] = claveIdempotencia;
    var opciones = { method: metodo.toLowerCase(), headers: cabeceras, muteHttpExceptions: true, followRedirects: false };
    if (metodo !== 'GET') { opciones.contentType = 'application/json'; opciones.payload = cuerpo; }
    try {
      var r = UrlFetchApp.fetch(cfg.baseUrl + rutaConQuery, opciones);
      var codigo = r.getResponseCode();
      if (codigo >= 500 && intento < 2) { Utilities.sleep(1000 * (intento + 1)); continue; }
      return { codigo: codigo, texto: r.getContentText('UTF-8') };
    } catch (e) {
      ultimoError = e;
      Utilities.sleep(1000 * (intento + 1));
    }
  }
  throw new Error('No fue posible conectar con TABI: ' + (ultimoError && ultimoError.message));
}

/** hex(HMAC-SHA256(secreto, METHOD\nPATH_CON_QUERY\nTIMESTAMP\nNONCE\nhex(SHA256(cuerpo)))) */
function tabiFirmar_(secreto, metodo, rutaConQuery, ts, nonce, cuerpo) {
  var hashCuerpo = tabiHex_(Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, cuerpo || '', Utilities.Charset.UTF_8));
  var mensaje = [metodo.toUpperCase(), rutaConQuery, ts, nonce, hashCuerpo].join('\n');
  return tabiHex_(Utilities.computeHmacSha256Signature(mensaje, secreto, Utilities.Charset.UTF_8));
}

function tabiHex_(bytes) {
  return bytes.map(function (b) { return ('0' + (b & 0xff).toString(16)).slice(-2); }).join('');
}

/** UUID estable a partir de un texto: el mismo evento reintentado usa la misma Idempotency-Key. */
function tabiUuidDeterminista_(semilla) {
  var h = tabiHex_(Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, semilla, Utilities.Charset.UTF_8));
  return h.slice(0, 8) + '-' + h.slice(8, 12) + '-4' + h.slice(13, 16) + '-' +
    ((parseInt(h.charAt(16), 16) & 0x3) | 0x8).toString(16) + h.slice(17, 20) + '-' + h.slice(20, 32);
}

/** Verifica la firma con el vector de prueba de docs/05. Ejecutar desde el editor. */
function tabiProbarFirma() {
  tfExigirEjecucionInterna_('tabiProbarFirma', arguments[0]); // SEC-002
  var obtenida = tabiFirmar_('secreto-de-ejemplo-NO-usar', 'POST',
    '/v1/tf/actions/0b6f1c2e-0000-4000-8000-000000000001/ack', '1796774400',
    '00112233445566778899aabbccddeeff', '{"task_id":"TAR-000123","project_id":"POI-0042"}');
  var esperada = 'f4168e473fc266a83c7c592e94563902fee944a84692a8267fd61f6fe38100bc';
  var resultado = { ok: obtenida === esperada, obtenida: obtenida, esperada: esperada };
  Logger.log(JSON.stringify(resultado, null, 2));
  return resultado;
}


/* ------------------------------------------------------------------ */
/* Utilidades                                                          */
/* ------------------------------------------------------------------ */

function tabiCorreoActual_() {
  var c = String(Session.getActiveUser().getEmail() || Session.getEffectiveUser().getEmail() || '').trim().toLowerCase();
  if (!c) throw new Error('No fue posible identificar la cuenta de Google que decide.');
  return c;
}

function tabiHoy_() {
  var d = new Date();
  return new Date(d.getFullYear(), d.getMonth(), d.getDate(), 12);
}

function tabiFecha_(iso) {
  var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(iso || '').trim());
  return m ? new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), 12) : '';
}

/* ------------------------------------------------------------------ */
/* Informe ejecutivo semanal (TABI docs/07). Solo lectura.             */
/* ------------------------------------------------------------------ */
var TABI_HOJA_INFORME = 'TABI_Informe';

function tabiVerInforme() {
  var r = tabiPedir_('GET', '/v1/tf/reports/latest?include_html=true', null, null);
  if (r.codigo === 404) { tabiAvisar_('TABI aún no ha generado informes para esta empresa.'); return; }
  if (r.codigo === 401) { tabiAvisar_('TABI rechazó la llave para el informe. Probablemente le falta el permiso "reports.read": pídalo al administrador de TABI.'); return; }
  if (r.codigo !== 200) throw new Error('TABI respondió ' + r.codigo + ': ' + r.texto.slice(0, 300));
  var inf = JSON.parse(r.texto);
  tabiEscribirInforme_(inf);
  var html = HtmlService.createHtmlOutput(inf.html).setWidth(1000).setHeight(700);
  SpreadsheetApp.getUi().showModalDialog(html, 'Informe semanal TABI · ' + inf.period_start + ' al ' + inf.period_end);
}

function tabiEscribirInforme_(inf) {
  var libro = SpreadsheetApp.getActiveSpreadsheet();
  var hoja = libro.getSheetByName(TABI_HOJA_INFORME) || libro.insertSheet(TABI_HOJA_INFORME);
  hoja.clear();
  var f = inf.figures, pf = f.portfolio || {}, v = f.verified, fi = f.findings, a = f.actions;
  var filas = [
    ['Informe semanal TABI', f.tenant.name],
    ['Semana', inf.period_start + ' al ' + inf.period_end],
    ['Versión', inf.version + ' · generado ' + inf.generated_at],
    ['Datos de cartera confiables', inf.data_reliable ? 'Sí' : 'No (' + (pf.reason || '') + ')'],
    ['', ''],
    ['Impacto verificado de la semana', v.period_impact],
    ['Impacto verificado acumulado', v.cumulative_impact],
    ['Saldo vencido al cierre', pf.available ? pf.overdue_amount : '—'],
    ['Variación semanal del saldo vencido (%)', pf.available && pf.overdue_change_pct !== null ? pf.overdue_change_pct : '—'],
    ['% vencido de la cartera', pf.available ? pf.overdue_pct : '—'],
    ['Hallazgos abiertos', fi.open_total],
    ['Hallazgos nuevos / cerrados en la semana', fi.new_in_period + ' / ' + fi.closed_in_period],
    ['Saldo en juego (potencial, no comprobado)', fi.potential_impact_open],
    ['Acciones esperando decisión', a.awaiting_decision],
    ['Acciones en curso', a.in_course],
    ['Acciones vencidas', a.overdue],
    ['Acciones ejecutadas / rechazadas en la semana', a.executed_in_period + ' / ' + a.rejected_in_period],
    ['Huella de las cifras (SHA-256)', inf.figures_sha256]
  ];
  hoja.getRange(1, 1, filas.length, 2).setValues(filas);
  hoja.getRange(1, 1, 1, 2).setFontWeight('bold');
  hoja.getRange(6, 2, 3, 1).setNumberFormat('$#,##0');
  hoja.getRange(13, 2).setNumberFormat('$#,##0');
  var fila = filas.length + 2;
  var vencidas = a.overdue_list.map(function (x) { return [x.owner, x.title || '', x.entity, x.due_date, x.days_late, x.task_id || '']; });
  hoja.getRange(fila, 1).setValue('Acciones vencidas').setFontWeight('bold');
  var cab = [['Responsable', 'Acción', 'Cliente', 'Compromiso', 'Días de atraso', 'Tarea']];
  hoja.getRange(fila + 1, 1, 1, 6).setValues(cab).setFontWeight('bold');
  if (vencidas.length) hoja.getRange(fila + 2, 1, vencidas.length, 6).setValues(vencidas);
  hoja.autoResizeColumns(1, 6);
}

function tabiAvisar_(texto) {
  try { SpreadsheetApp.getUi().alert(texto); } catch (e) { Logger.log(texto); }
}
