"""Autenticación HMAC, motor de BD e idempotencia de la API de TABI (contracts/tabi-api.v1.yaml).

Toda falla de autenticación responde lo mismo (401 "firma inválida") para no dar pistas.
El tenant sale de la clave de integración, nunca del cuerpo ni de la URL.
"""

import hashlib
import hmac
import json
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from tabi.config import get_settings
from tabi.db import make_engine, tenant_transaction
from tabi.security import decrypt, sign

WINDOW_SECONDS = 300
KEY_ID = re.compile(r"^tk_[a-z0-9]{12}$")
NONCE = re.compile(r"^[0-9a-f]{32,128}$")
SIGNATURE = re.compile(r"^[0-9a-f]{64}$")
_engine: Engine | None = None


def engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = make_engine(get_settings().database_url)
    return _engine


def reset_engine() -> None:  # pruebas
    global _engine
    if _engine is not None:
        _engine.dispose()
    _engine = None


@dataclass(frozen=True)
class Caller:
    key_id: str
    tenant_id: str
    client_system: str
    scopes: tuple[str, ...]

    @property
    def actor(self) -> str:
        return f"{self.client_system}:{self.key_id}"


UNAUTHORIZED = HTTPException(status_code=401, detail="firma inválida")


def path_with_query(request: Request) -> str:
    path = request.scope.get("raw_path", request.url.path.encode()).decode("latin-1")
    query = request.scope.get("query_string", b"").decode("latin-1")
    return f"{path}?{query}" if query else path


def _verify(method: str, pq: str, headers, body: bytes, scope: str) -> Caller:
    key_id = headers.get("x-tabi-key-id", "")
    ts = headers.get("x-tabi-timestamp", "")
    nonce = headers.get("x-tabi-nonce", "")
    signature = headers.get("x-tabi-signature", "")
    if not (KEY_ID.fullmatch(key_id) and ts.isdigit() and len(ts) <= 12 and NONCE.fullmatch(nonce)
            and SIGNATURE.fullmatch(signature)):
        raise UNAUTHORIZED
    if abs(time.time() - int(ts)) > WINDOW_SECONDS:
        raise UNAUTHORIZED
    with engine().begin() as conn:
        row = conn.execute(text("""
            SELECT tenant_id, client_system, scopes, secret_enc FROM tabi.integration_keys
             WHERE key_id = :k AND status IN ('active','rotating') AND (expires_at IS NULL OR expires_at > now())
        """), {"k": key_id}).first()
        if row is None:
            raise UNAUTHORIZED
        try:
            secret = decrypt(get_settings().secrets_key, row.secret_enc)
        except Exception:  # clave maestra incorrecta o dato corrupto
            raise UNAUTHORIZED from None
        if not hmac.compare_digest(sign(secret, method, pq, ts, nonce, body), signature):
            raise UNAUTHORIZED
        if scope not in row.scopes:
            raise UNAUTHORIZED
        conn.execute(text("DELETE FROM tabi.used_nonces WHERE seen_at < now() - interval '10 minutes'"))
        fresh = conn.execute(text("""
            INSERT INTO tabi.used_nonces (key_id, nonce) VALUES (:k, :n) ON CONFLICT DO NOTHING RETURNING nonce
        """), {"k": key_id, "n": nonce}).first()
        if fresh is None:
            raise UNAUTHORIZED  # repetición (replay)
    return Caller(key_id, row.tenant_id, row.client_system, tuple(row.scopes))


def signed(scope: str) -> Callable:
    async def dependency(request: Request) -> Caller:
        body = await request.body()
        return await run_in_threadpool(_verify, request.method, path_with_query(request),
                                       request.headers, body, scope)
    return dependency


Handler = Callable[[Connection], tuple[int, dict]]


def idempotent(request: Request, body: bytes, caller: Caller, handler: Handler) -> JSONResponse:
    """Ejecuta `handler` una sola vez por Idempotency-Key (24 h). Repetir devuelve la respuesta guardada."""
    raw_key = request.headers.get("idempotency-key", "")
    try:
        key = str(uuid.UUID(raw_key))
    except ValueError:
        return JSONResponse({"detail": "Idempotency-Key (UUID) obligatorio"}, status_code=422)
    request_hash = hashlib.sha256(b"\n".join([request.method.encode(), path_with_query(request).encode(),
                                              body])).hexdigest()

    def stored(conn: Connection) -> JSONResponse | None:
        prev = conn.execute(text("""
            SELECT request_hash, response_status, response_body FROM tabi.idempotency_records
             WHERE idempotency_key = :k AND created_at >= now() - interval '24 hours'
        """), {"k": key}).first()
        if prev is None:
            return None
        if prev.request_hash != request_hash:
            return JSONResponse({"detail": "Idempotency-Key ya usada con otra solicitud"}, status_code=422)
        return JSONResponse(prev.response_body, status_code=prev.response_status,
                            headers={"Idempotent-Replay": "true"})

    for attempt in range(2):
        try:
            with tenant_transaction(engine(), caller.tenant_id) as conn:
                conn.execute(text("DELETE FROM tabi.idempotency_records WHERE created_at < now() - interval '24 hours'"))
                replay = stored(conn)
                if replay is not None:
                    return replay
                status, payload = handler(conn)
                conn.execute(text("""
                    INSERT INTO tabi.idempotency_records (tenant_id, idempotency_key, request_hash,
                                                          response_status, response_body)
                    VALUES (current_setting('app.tenant_id'), :k, :h, :s, CAST(:b AS jsonb))
                """), {"k": key, "h": request_hash, "s": status, "b": json.dumps(payload, default=str)})
            return JSONResponse(json.loads(json.dumps(payload, default=str)), status_code=status)
        except IntegrityError:
            if attempt:
                break
            # carrera con la misma clave: el segundo intento devuelve lo que guardó la otra solicitud
    raise HTTPException(status_code=409, detail="solicitud concurrente con la misma Idempotency-Key")
