"""SM360 Core API: ingesta del conector ERP y Metrics API (contracts/sm360-metrics-api.v1.yaml).

Solo red interna en el MVP (Caddy no la publica). Autenticación:
- /v1/ingest/*      llave de ingesta  (Authorization: Bearer ik_xxx.secreto) -> rol sm360_ingest
- /v1/collections/* token de servicio (Authorization: Bearer st_xxx.secreto) -> rol sm360_reader
En ambos casos el tenant lo fija la credencial y se aplica con RLS.
"""

from datetime import date
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import Engine, text

from sm360core import __version__, ingest, metrics, snapshot
from sm360core.auth import AuthError, verify_ingest_key, verify_service_token
from sm360core.config import get_settings
from sm360core.db import make_engine, tenant_transaction

app = FastAPI(title="SM360 Core API", version=__version__, docs_url=None, redoc_url=None)
_engines: dict[str, Engine] = {}


def ingest_engine() -> Engine:
    if "ingest" not in _engines:
        _engines["ingest"] = make_engine(get_settings().ingest_database_url)
    return _engines["ingest"]


def reader_engine() -> Engine:
    if "reader" not in _engines:
        _engines["reader"] = make_engine(get_settings().reader_database_url)
    return _engines["reader"]


def _bearer(authorization: str | None) -> str | None:
    if authorization and authorization.startswith("Bearer "):
        return authorization[7:].strip()
    return None


UNAUTHORIZED = HTTPException(status_code=401, detail="credencial inválida",
                             headers={"WWW-Authenticate": "Bearer"})


def ingest_tenant(authorization: str | None = Header(default=None)) -> str:
    try:
        with ingest_engine().begin() as conn:
            return verify_ingest_key(conn, _bearer(authorization))
    except AuthError:
        raise UNAUTHORIZED from None


def reader_tenant(authorization: str | None = Header(default=None)) -> str:
    try:
        with reader_engine().begin() as conn:
            return verify_service_token(conn, _bearer(authorization))[1]
    except AuthError:
        raise UNAUTHORIZED from None


@app.get("/health")
def health() -> JSONResponse:
    try:
        with reader_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        return JSONResponse({"status": "ok", "db": "ok", "version": __version__})
    except Exception:
        return JSONResponse({"status": "degraded", "db": "error", "version": __version__}, status_code=503)


# ------------------------------------------------------------------ ingesta
class CustomerIn(BaseModel):
    customer_code: str = Field(min_length=1, max_length=50)
    customer_name: str = Field(min_length=1, max_length=200)
    tax_id: str | None = Field(default=None, max_length=20)
    is_natural_person: bool | None = None
    credit_limit: float | None = Field(default=None, ge=0)
    payment_terms_days: int | None = Field(default=None, ge=0, le=365)
    sales_person: str | None = Field(default=None, max_length=100)


class DocumentIn(BaseModel):
    doc_entry: int = Field(ge=1)
    doc_type: Literal["INVOICE", "DOWN_PAYMENT", "DEBIT_NOTE", "CREDIT_NOTE"]
    doc_num: int = Field(ge=1)
    customer_code: str = Field(min_length=1, max_length=50)
    doc_date: date
    due_date: date
    total_amount: float
    paid_to_date: float
    canceled: bool = False
    source_create_date: date | None = None
    source_update_date: date | None = None


class BatchIn(BaseModel):
    source_system: str = Field(min_length=1, max_length=50)
    as_of: date = Field(description="Fecha de negocio de los datos; se toma la foto de ese día")
    customers: list[CustomerIn] = []
    documents: list[DocumentIn] = []


@app.post("/v1/ingest/batch")
def ingest_batch(batch: BatchIn, tenant_id: str = Depends(ingest_tenant)) -> dict:
    if len(batch.customers) + len(batch.documents) > get_settings().max_batch_rows:
        raise HTTPException(status_code=413, detail="lote demasiado grande")
    with tenant_transaction(ingest_engine(), tenant_id) as conn:
        run_id = ingest.start_sync_run(conn, batch.source_system, "ar_documents")
        ingest.upsert_customers(conn, [c.model_dump() for c in batch.customers])
        ingest.upsert_documents(conn, [d.model_dump() for d in batch.documents], run_id)
        rows = snapshot.take_snapshot(conn, batch.as_of)
        ingest.finish_sync_run(conn, run_id, len(batch.customers) + len(batch.documents))
    return {"sync_run_id": run_id, "customers": len(batch.customers),
            "documents": len(batch.documents), "snapshot_date": batch.as_of.isoformat(), "snapshot_rows": rows}


# ------------------------------------------------------------- Metrics API
@app.get("/v1/collections/freshness")
def get_freshness(tenant_id: str = Depends(reader_tenant)) -> dict:
    with tenant_transaction(reader_engine(), tenant_id) as conn:
        return metrics.freshness(conn)


@app.get("/v1/collections/open-items")
def get_open_items(as_of: date, overdue_only: bool = False, customer_code: str | None = None,
                   cursor: str | None = Query(default=None, pattern=r"^\d{1,7}$"),
                   tenant_id: str = Depends(reader_tenant)) -> dict:
    with tenant_transaction(reader_engine(), tenant_id) as conn:
        return metrics.open_items(conn, as_of, overdue_only, customer_code, offset=int(cursor or 0))


@app.get("/v1/collections/payment-behavior")
def get_payment_behavior(as_of: date, window_days: int = Query(default=90, ge=7, le=365),
                         customer_code: str | None = None, tenant_id: str = Depends(reader_tenant)) -> dict:
    with tenant_transaction(reader_engine(), tenant_id) as conn:
        return metrics.payment_behavior(conn, as_of, window_days, customer_code)


@app.get("/v1/collections/documents/status")
def get_documents_status(as_of: date, doc_entries: str = Query(max_length=5500, pattern=r"^\d{1,10}(,\d{1,10})*$"),
                         tenant_id: str = Depends(reader_tenant)) -> dict:
    ids = sorted({int(x) for x in doc_entries.split(",")})
    if len(ids) > 500:
        raise HTTPException(status_code=422, detail="máximo 500 documentos por consulta")
    with tenant_transaction(reader_engine(), tenant_id) as conn:
        return metrics.documents_status(conn, ids, as_of)
