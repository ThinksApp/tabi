"""Transacciones con el tenant fijado (RLS). Copia deliberada del patrón de tabi.db (ADR-010)."""

import re
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Connection, Engine, create_engine, text

TENANT_ID_PATTERN = re.compile(r"^[a-z0-9-]{3,50}$")


class InvalidTenantError(ValueError):
    pass


def make_engine(url: str) -> Engine:
    return create_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=5)


def validate_tenant_id(tenant_id: object) -> str:
    if not isinstance(tenant_id, str) or not TENANT_ID_PATTERN.fullmatch(tenant_id):
        raise InvalidTenantError("tenant_id inválido")
    return tenant_id


@contextmanager
def tenant_transaction(engine: Engine, tenant_id: str) -> Iterator[Connection]:
    validate_tenant_id(tenant_id)
    with engine.begin() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant_id})
        yield conn
