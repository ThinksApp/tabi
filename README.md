# TABI — ThinksApp Agentic Business Intelligence

Núcleo de agentes que conecta **SmartMetrics360** (datos y KPIs) con **ThinksFlow** (gestión de acciones) para cerrar el ciclo dato → hallazgo → acción → verificación.

Antes de nada lee [`CHECKPOINT.md`](CHECKPOINT.md) (estado del proyecto) y [`docs/02-arquitectura-solucion.md`](docs/02-arquitectura-solucion.md).

## Estructura

| Carpeta | Contenido |
|---|---|
| `docs/` | Diagnóstico, arquitectura y registro de decisiones (ADR) |
| `contracts/` | Esquemas JSON (hallazgo, acción) y OpenAPI (TABI, SM360 Metrics) |
| `db/` | Modelo de datos de referencia y `bootstrap_roles.sql` (roles de PostgreSQL) |
| `migrations/` | Alembic; el SQL de cada migración está en `migrations/sql/` |
| `src/tabi/` | Código: `db.py` (transacción por empresa), `api/`, `worker/` |
| `deploy/` | Caddy e inicialización de PostgreSQL para Docker |
| `tests/` | Pruebas contra PostgreSQL real (aislamiento, privilegios, idempotencia, auditoría) |

## Seguridad en la base (resumen)

- Toda tabla con `tenant_id` tiene **Row Level Security forzado**. El tenant se fija por transacción con `tabi.db.tenant_transaction(engine, tenant_id)`. Sin tenant, no se ve nada.
- Hay un rol por proceso (`tabi_runtime`, `tabi_api`, `sm360_ingest`, `sm360_reader`). Ninguno es superusuario. Solo `tabi_admin` (operación humana) omite RLS.
- El runtime de agentes **no puede** modificar su configuración, autonomía, presupuesto ni permisos.
- `tabi.audit_log` es de solo inserción y está encadenada por hash dentro de cada empresa.

## Ejecutar en un servidor (Docker)

```bash
cp .env.example .env        # completar contraseñas (solo letras y números)
docker compose up -d db
docker compose run --rm migrate
docker compose up -d
```

## Pruebas

Requieren un PostgreSQL (versión 14 o superior) con un superusuario de pruebas:

```bash
export TABI_TEST_PG_SUPERUSER_URL=postgresql+psycopg://usuario:clave@localhost:55432/postgres
pip install -e ".[dev]"
pytest
```

Cada ejecución crea una base temporal, aplica `bootstrap_roles.sql` y las migraciones, y al terminar la elimina. Los roles son globales del clúster: usa un clúster dedicado a pruebas.

En el equipo de desarrollo actual (Windows) las pruebas corren dentro de WSL Ubuntu con `wsl -d Ubuntu -- bash /mnt/c/Claude_Proyects_ThinksApp/tabi/scripts/pruebas_wsl.sh`, contra un clúster PostgreSQL 14 propio en el puerto 55432 (`~/tabi-pgtest`). Producción usa PostgreSQL 16.
