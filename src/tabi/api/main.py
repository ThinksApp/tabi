"""API de TABI (Fase 2a: solo salud). Los endpoints del contrato llegan en la Fase 2c."""

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text

from tabi import __version__
from tabi.config import get_settings
from tabi.db import make_engine

app = FastAPI(title="TABI API", version=__version__, docs_url=None, redoc_url=None)
_engine = None


def engine():
    global _engine
    if _engine is None:
        _engine = make_engine(get_settings().database_url)
    return _engine


@app.get("/health")
def health() -> JSONResponse:
    try:
        with engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        db = "ok"
    except Exception:  # no exponer detalles internos
        db = "error"
    status = 200 if db == "ok" else 503
    return JSONResponse({"status": "ok" if db == "ok" else "degraded", "db": db, "version": __version__},
                        status_code=status)
