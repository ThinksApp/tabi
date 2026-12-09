"""Prueba de humo de la API firmada en un servidor (se ejecuta en el contenedor tabi-admin).

Crea una llave temporal de solo lectura para la empresa indicada, llama a GET /v1/tf/actions
con firma válida e inválida, y revoca la llave. No imprime el secreto.
  docker compose run --rm -T -v ./scripts:/scripts:ro --entrypoint python tabi-admin /scripts/smoke_api_tf.py demo-cl
"""

import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.request

from sqlalchemy import text

from tabi.config import get_settings
from tabi.db import make_engine
from tabi.security import encrypt, new_integration_secret, sign

tenant = sys.argv[1]
base = os.environ.get("SMOKE_BASE_URL", "http://api:8000")
key_id, secret = new_integration_secret()
admin = make_engine(os.environ["TABI_ADMIN_DATABASE_URL"])
with admin.begin() as conn:
    conn.execute(text("INSERT INTO tabi.integration_keys (key_id, tenant_id, client_system, scopes, secret_enc) "
                      "VALUES (:k, :t, 'thinksflow', ARRAY['tf.actions'], :e)"),
                 {"k": key_id, "t": tenant, "e": encrypt(get_settings().secrets_key, secret)})


def get(path, good=True):
    ts, nonce = str(int(time.time())), secrets.token_hex(16)
    sig = sign(secret if good else "otro", "GET", path, ts, nonce, b"")
    req = urllib.request.Request(base + path, headers={"X-TABI-Key-Id": key_id, "X-TABI-Timestamp": ts,
                                                       "X-TABI-Nonce": nonce, "X-TABI-Signature": sig})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, None


try:
    status, body = get("/v1/tf/actions?limit=100")
    print("firma válida:", status, "acciones:", len(body["items"]) if body else None,
          "estados:", sorted({i["status"] for i in body["items"]}) if body else None)
    print("firma inválida:", get("/v1/tf/actions", good=False)[0])
finally:
    with admin.begin() as conn:
        conn.execute(text("UPDATE tabi.integration_keys SET status = 'revoked' WHERE key_id = :k"), {"k": key_id})
    print("llave temporal revocada")
