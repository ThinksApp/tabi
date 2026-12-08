"""Entorno de Alembic para TABI.

Las migraciones se escriben en SQL explícito (migrations/sql/) y se ejecutan
con el rol tabi_owner. No se usa autogenerate: el esquema de seguridad (RLS,
privilegios, triggers) debe quedar escrito y revisable.
"""

import os

from alembic import context
from sqlalchemy import create_engine, pool

url = os.environ.get("TABI_MIGRATIONS_DATABASE_URL")
if not url:
    raise RuntimeError("Falta TABI_MIGRATIONS_DATABASE_URL (conexión como tabi_owner).")

engine = create_engine(url, poolclass=pool.NullPool)

with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=None, transaction_per_migration=True)
    with context.begin_transaction():
        context.run_migrations()
