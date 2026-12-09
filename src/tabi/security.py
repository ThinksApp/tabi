"""Firma HMAC de la API (contracts/tabi-api.v1.yaml) y cifrado de secretos de integración (Fernet).

La función `sign` es la referencia exacta que debe replicar el cliente (ThinksFlow, Apps Script):
  HMAC-SHA256(secret, METHOD \n PATH_WITH_QUERY \n TIMESTAMP \n NONCE \n hex(SHA256(body)))
"""

import hashlib
import hmac
import secrets
import string

from cryptography.fernet import Fernet

_ID_ALPHABET = string.ascii_lowercase + string.digits


def body_hash(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def sign(secret: str, method: str, path_with_query: str, timestamp: str, nonce: str, body: bytes) -> str:
    message = "\n".join([method.upper(), path_with_query, timestamp, nonce, body_hash(body)])
    return hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()


def new_integration_secret() -> tuple[str, str]:
    """(key_id, secreto). El secreto se entrega una sola vez y se guarda cifrado."""
    return "tk_" + "".join(secrets.choice(_ID_ALPHABET) for _ in range(12)), secrets.token_urlsafe(32)


def encrypt(master_key: str, secret: str) -> bytes:
    return Fernet(master_key.encode()).encrypt(secret.encode())


def decrypt(master_key: str, token: bytes) -> str:
    return Fernet(master_key.encode()).decrypt(bytes(token)).decode()


def new_master_key() -> str:
    return Fernet.generate_key().decode()
