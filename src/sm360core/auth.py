"""Credenciales de SM360 Core: llaves de ingesta (conector ERP) y tokens de servicio (Metrics API).

Formato entregado: "<id>.<secreto>". Solo se guarda SHA-256 del secreto; la comparación
es en tiempo constante. Las mismas respuestas para "no existe" y "secreto incorrecto".
"""

import hashlib
import hmac
import secrets
import string

from sqlalchemy import Connection, text

_ID_ALPHABET = string.ascii_lowercase + string.digits


class AuthError(Exception):
    pass


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def new_credential(prefix: str) -> tuple[str, str]:
    """Devuelve (id, credencial completa). La credencial completa se muestra una sola vez."""
    cred_id = prefix + "".join(secrets.choice(_ID_ALPHABET) for _ in range(12))
    secret = secrets.token_urlsafe(32)
    return cred_id, f"{cred_id}.{secret}"


def _split(credential: str | None) -> tuple[str, str]:
    if not credential or credential.count(".") != 1:
        raise AuthError()
    cred_id, secret = credential.split(".")
    if not cred_id or not secret or len(credential) > 200:
        raise AuthError()
    return cred_id, secret


def verify_ingest_key(conn: Connection, credential: str | None) -> str:
    """Devuelve el tenant de la llave. La conexión no necesita tenant (tabla sin RLS)."""
    key_id, secret = _split(credential)
    row = conn.execute(text(
        "SELECT tenant_id, secret_sha256 FROM sm360.ingest_keys WHERE key_id = :k AND status = 'active'"),
        {"k": key_id}).first()
    expected = row.secret_sha256 if row else "0" * 64
    if not hmac.compare_digest(sha256_hex(secret), expected) or row is None:
        raise AuthError()
    conn.execute(text("UPDATE sm360.ingest_keys SET last_used_at = now() WHERE key_id = :k"), {"k": key_id})
    return row.tenant_id


def verify_service_token(conn: Connection, credential: str | None) -> tuple[str, str]:
    """Devuelve (consumidor, tenant). El tenant lo fija el token, nunca el cliente."""
    token_id, secret = _split(credential)
    row = conn.execute(text(
        "SELECT consumer, tenant_id, secret_sha256 FROM sm360.service_tokens "
        "WHERE token_id = :t AND status = 'active'"), {"t": token_id}).first()
    expected = row.secret_sha256 if row else "0" * 64
    if not hmac.compare_digest(sha256_hex(secret), expected) or row is None:
        raise AuthError()
    conn.execute(text("UPDATE sm360.service_tokens SET last_used_at = now() WHERE token_id = :t"), {"t": token_id})
    return row.consumer, row.tenant_id
