"""Acceso a la base con aislamiento por empresa.

Toda lectura o escritura de datos de negocio pasa por `tenant_transaction`, que
fija `app.tenant_id` SOLO para la transacción en curso (set_config(..., true)).
Al terminar la transacción el valor desaparece, así que una conexión reutilizada
del pool no arrastra el tenant anterior. Sin tenant, RLS no devuelve filas.
"""

import re
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Connection, Engine, create_engine, text

TENANT_ID_PATTERN = re.compile(r"^[a-z0-9-]{3,50}$")


class InvalidTenantError(ValueError):
    pass


def make_engine(url: str) -> Engine:
    return create_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=5)


def validate_tenant_id(tenant_id: str) -> str:
    if not isinstance(tenant_id, str) or not TENANT_ID_PATTERN.fullmatch(tenant_id):
        raise InvalidTenantError("tenant_id inválido")
    return tenant_id


@contextmanager
def tenant_transaction(engine: Engine, tenant_id: str) -> Iterator[Connection]:
    """Abre una transacción con el tenant fijado; commit al salir, rollback si hay error."""
    validate_tenant_id(tenant_id)
    with engine.begin() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant_id})
        yield conn
