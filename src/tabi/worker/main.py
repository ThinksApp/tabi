"""Worker de TABI: ejecuta los agentes programados y la verificación de hallazgos de cada empresa.

Respeta TABI_KILL_SWITCH (no ejecuta nada) y la suspensión por instancia (el motor
registra la ejecución como 'skipped'). Una empresa con error no detiene a las demás.
"""

import logging
import signal
import time

from tabi.agents import cobranzas
from tabi.agents.engine import run_collections
from tabi.agents.metrics_client import MetricsClient, http_fetch
from tabi.agents.overdue import mark_overdue
from tabi.agents.schedule import has_queued, is_due
from tabi.agents.verifier import run_verifications
from tabi.ai.writer import writer_from_settings
from tabi.reports import weekly
from tabi.config import get_settings
from tabi.db import make_engine, tenant_transaction

log = logging.getLogger("tabi.worker")
_running = True


def _stop(*_):
    global _running
    _running = False


def tick(engine, settings) -> None:
    if settings.kill_switch_on:
        log.warning("TABI_KILL_SWITCH activo: no se ejecutan agentes")
        return
    tokens = settings.sm360_token_map()
    if not tokens:
        log.info("latido: ninguna empresa con agente programado (TABI_SM360_TOKENS vacío)")
    for tenant_id, token in sorted(tokens.items()):
        try:
            with tenant_transaction(engine, tenant_id) as conn:
                queued = has_queued(conn, cobranzas.AGENT_CODE)
                due = not queued and is_due(conn, cobranzas.AGENT_CODE)
            if queued or due:
                result = run_collections(engine, tenant_id, MetricsClient(http_fetch(settings.sm360_url, token)),
                                         trigger="schedule", kill_switch=settings.kill_switch_on,
                                         writer=writer_from_settings(engine, tenant_id, settings))
                log.info("ejecución %s: %s", tenant_id, {k: result.get(k) for k in
                         ("status", "findings_new", "findings_updated", "actions_proposed", "skip_reason", "error")})
        except Exception:  # noqa: BLE001
            log.exception("error al procesar la empresa %s", tenant_id)
        # Verificación de hallazgos (docs/06): solo consulta SM360 si hay verificaciones vencidas.
        try:
            v = run_verifications(engine, tenant_id, MetricsClient(http_fetch(settings.sm360_url, token)),
                                  kill_switch=settings.kill_switch_on)
            if v.get("scheduled") or v.get("verified") or v.get("postponed"):
                log.info("verificación %s: %s", tenant_id, v)
        except Exception:  # noqa: BLE001
            log.exception("error al verificar hallazgos de la empresa %s", tenant_id)
    # Mantenimiento determinista de acciones (no depende de SM360): vencidas por fecha compromiso.
    for tenant_id in settings.tenant_list():
        try:
            with tenant_transaction(engine, tenant_id) as conn:
                vencidas = mark_overdue(conn)
            if vencidas:
                log.info("acciones vencidas %s: %d", tenant_id, len(vencidas))
        except Exception:  # noqa: BLE001
            log.exception("error al marcar vencidas en la empresa %s", tenant_id)
        # Informe ejecutivo semanal (docs/07): lunes desde las 08:00 locales, una vez por semana.
        try:
            with tenant_transaction(engine, tenant_id) as conn:
                due = weekly.is_due(conn)
            if due:
                token = tokens.get(tenant_id)
                metrics = MetricsClient(http_fetch(settings.sm360_url, token)) if token else None
                log.info("informe semanal %s: %s", tenant_id, weekly.generate(
                    engine, tenant_id, metrics, writer=writer_from_settings(engine, tenant_id, settings)))
        except Exception:  # noqa: BLE001
            log.exception("error al generar el informe de la empresa %s", tenant_id)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format='{"ts":"%(asctime)s","level":"%(levelname)s","msg":"%(message)s"}')
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    settings = get_settings()
    engine = make_engine(settings.database_url)
    log.info("worker iniciado")
    while _running:
        tick(engine, settings)
        for _ in range(settings.worker_poll_seconds):
            if not _running:
                break
            time.sleep(1)
    log.info("worker detenido")


if __name__ == "__main__":
    main()
