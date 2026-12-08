"""Worker de agentes (Fase 2a: esqueleto).

Por ahora solo confirma que puede conectarse y respeta el interruptor global.
La cola (SELECT ... FOR UPDATE SKIP LOCKED sobre tabi.agent_runs) llega en la Fase 2c.
"""

import logging
import signal
import time

from sqlalchemy import text

from tabi.config import get_settings
from tabi.db import make_engine

log = logging.getLogger("tabi.worker")
_running = True


def _stop(*_):
    global _running
    _running = False


def main() -> None:
    logging.basicConfig(level=logging.INFO, format='{"ts":"%(asctime)s","level":"%(levelname)s","msg":"%(message)s"}')
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    settings = get_settings()
    engine = make_engine(settings.database_url)
    log.info("worker iniciado")
    while _running:
        if settings.kill_switch_on:
            log.warning("TABI_KILL_SWITCH activo: no se ejecutan agentes")
        else:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            log.info("latido: sin trabajo pendiente (cola disponible en Fase 2c)")
        for _ in range(settings.worker_poll_seconds):
            if not _running:
                break
            time.sleep(1)
    log.info("worker detenido")


if __name__ == "__main__":
    main()
