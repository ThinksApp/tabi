"""API de TABI (contracts/tabi-api.v1.yaml): salud, /v1/tf/* (ThinksFlow) y /v1/admin/*."""

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text

from tabi import __version__
from tabi.api import admin, tf
from tabi.api.deps import engine

app = FastAPI(title="TABI API", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(tf.router)
app.include_router(admin.router)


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
