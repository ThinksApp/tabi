# TABI — Servidor de producción (Vultr Santiago)

**Creado:** 2026-12-08 · **Estado:** en línea en `https://tabi.thinksapp.cl` (desde 2026-12-09); solo se exponen `/health` y `/v1/tf/*`

## Ficha

| Dato | Valor |
|---|---|
| Proveedor / región | Vultr, Santiago (`scl`) |
| Instancia | `tabi-prod-01` · id `9fcf397b-4bf6-43d5-bb10-847988b9e563` |
| Plan | `vhf-2c-2gb`: 2 vCPU, 2 GB RAM, 80 GB NVMe. USD 18/mes más respaldos ≈ USD 22/mes |
| Nota | El plan aprobado inicialmente (`vc2-2c-4gb`) no tenía disponibilidad en Santiago el 2026-12-08 |
| IPv4 / IPv6 | `64.176.30.94` / `2001:19f0:c800:21a1:5400:07ff:fe25:9b86` |
| Sistema | Ubuntu 24.04.5 LTS, zona horaria UTC, swap de 7,7 GB (`/swapfile`, swappiness 10) |
| Respaldos Vultr | Automáticos, **diarios a las 07:00 UTC** |
| Docker | Engine 29.10, Compose v5.8, desde el repositorio oficial de Docker; logs rotados (10 MB × 5) |

## Acceso
- Solo por SSH con llave, usuario `tabi`: `ssh -i ~/.ssh/tabi_vultr_ed25519 tabi@64.176.30.94`
- La llave privada está solo en el equipo de Francisco (`C:\Users\dell\.ssh\tabi_vultr_ed25519`, sin frase de paso). La pública está registrada en Vultr como `tabi-vultr-santiago`.
- `root` no puede entrar por SSH, y las contraseñas están desactivadas (`/etc/ssh/sshd_config.d/00-tabi-hardening.conf`, `AllowUsers tabi`).
- `tabi` tiene sudo sin contraseña y pertenece al grupo `docker`. Ambos equivalen a acceso root: proteger la llave.

## Red
- UFW: entrada denegada por defecto; 22/tcp con límite de intentos, 80/tcp y 443/tcp (para Caddy).
- fail2ban activo para SSH (5 intentos, bloqueo de 1 h).
- PostgreSQL, la API y el worker **no publican puertos** en el host: solo existen en la red interna de Docker.
- Actualizaciones de seguridad automáticas (`unattended-upgrades`).

## Aplicación
- Código en `/opt/tabi`, copiado con `git archive` desde el repo local. La VM **no tiene credenciales de GitHub**.
- `/opt/tabi/.env` tiene permisos 600. Las contraseñas se generaron **en el servidor** y no existen en ningún otro lugar. Si se pierde la VM, se pierden: hay que respaldar este archivo de forma segura (tarea pendiente).
- Servicios activos: `db` (PostgreSQL 16), `api`, `worker`, `sm360-core` (solo red interna). `caddy` activo con certificado de Let's Encrypt (renovación automática).
- Migración aplicada: `0004_api_tf`.
- `TABI_SECRETS_KEY` (clave maestra Fernet de las llaves de integración) está solo en `.env`. Respaldarla junto con el resto.
- **Siempre** construir con `--profile tools`: `migrate` y `sm360-admin` tienen su propia imagen y, si no, quedan con código viejo (ocurrió el 2026-12-08).

## Datos demo (Fase 2b)
- Tenant `demo-cl` con datos **sintéticos** (semilla 42, corte 2026-12-08): 45 clientes, 340 documentos, 180 días de fotos diarias, más la foto del 2026-12-09.
- Verificado por la Metrics API: frescura OK, cartera abierta CLP 162,5 MM (40,55 % vencida), C-PL01 pasó de 0 a 35 días de atraso promedio, token falso → 401.
- Administración: `docker compose run --rm sm360-admin <create-tenant|create-ingest-key|create-service-token|seed-demo|snapshot> ...`. `seed-demo` solo acepta tenants `demo-*`.
- Token de servicio de TABI para `demo-cl`: creado en el servidor y guardado solo en `.env` como `TABI_SM360_MANUAL_TOKENS` (lo usa `tabi-admin`; el worker no lo programa).
- Agente de Cobranzas: `docker compose run --rm tabi-admin <create-agent|run|findings> ...` (ver `src/tabi/cli.py`).

## Operación

```bash
cd /opt/tabi
docker compose ps
docker compose logs --tail 50 api worker
docker compose exec -T api python -c "import urllib.request;print(urllib.request.urlopen('http://localhost:8000/health').read().decode())"
```

**Publicar una versión nueva** (desde el equipo de desarrollo):

```bash
git archive --format=tar HEAD | ssh -i ~/.ssh/tabi_vultr_ed25519 tabi@64.176.30.94 'tar -x -C /opt/tabi'
ssh -i ~/.ssh/tabi_vultr_ed25519 tabi@64.176.30.94 'cd /opt/tabi && docker compose --profile tools build -q && docker compose run --rm migrate && docker compose up -d api worker sm360-core'
```

**Pruebas en el servidor:** siempre contra un PostgreSQL **desechable** en una red separada (`tabi-test`), **nunca** contra `db`. `bootstrap_roles.sql` cambia las contraseñas de los roles del clúster donde se ejecuta. El 2026-12-08 pasaron 35 de 35 con PostgreSQL 16.16.

**Interruptor de emergencia:** poner `TABI_KILL_SWITCH=on` en `.env` y ejecutar `docker compose up -d worker`.

## Respaldo y restauración (desde 2026-12-10)
- **Qué:** `pg_dump -Fc` de la base `tabi`, roles globales (sin contraseñas) y `/opt/tabi/.env` (incluye `TABI_SECRETS_KEY`), con `MANIFIESTO` y `SHA256SUMS`, empaquetados en `tar` y cifrados con **age**.
- **Cuándo:** cron del usuario `tabi`, diario a las 06:30 UTC (03:30 Chile): `/opt/tabi/deploy/respaldo/respaldo.sh`. Registro en `/opt/tabi/respaldo/respaldo.log`. En la VM queda solo la copia cifrada de la última ejecución.
- **Dónde:** Backblaze B2, cuenta de Francisco (`francisco.calderon@thinksapp.cl`), región US East, bucket privado `thinksapp-tabi-respaldos` (cifrado SSE-B2, **Object Lock** con retención por defecto de 30 días en modo compliance, ciclo de vida: prefijo `tabi/` se oculta a los 31 días y se borra al día siguiente). Ruta: `tabi/AAAA/MM/tabi-<fecha>.tar.age`.
- **Credenciales en la VM:** `/opt/tabi/respaldo/b2.env` (600): llave de aplicación `tabi-prod-01-respaldos`, keyID `00540d71df0b20b0000000001`, **solo escritura**, limitada al bucket y al prefijo `tabi/` (no puede leer ni borrar). `/opt/tabi/respaldo/age.pub`: llave pública `age109pjslmhea3zr9dyp54q5dywe2cuv7u5ydkc43ey0mwwj6p3fvssufqs2x`.
- **Llave privada (descifrar):** NO está en la VM. La custodia Francisco: Gestor de contraseñas de Google (entrada `backblaze.com`, campo Nota; guardada el 2026-12-10) + `C:\Users\dell\.tabi\respaldo-age-privada.txt` (solo su usuario). Sin ella los respaldos son ilegibles.
- **Prueba de restauración (2026-12-10):** descifrado del primer respaldo, 5/5 sumas OK, `pg_restore --list` con 24 tablas con datos, `TABI_SECRETS_KEY` presente.

**Restaurar** (en una VM nueva con Docker y el repo en `/opt/tabi`):
1. Descargar el archivo desde la consola de Backblaze (Browse Files) o con una llave de **lectura** creada para la ocasión (borrarla después).
2. `age -d -i respaldo-age-privada.txt tabi-<fecha>.tar.age | tar -xf -` y `sha256sum -c SHA256SUMS`.
3. `cp env /opt/tabi/.env && chmod 600 /opt/tabi/.env`; `docker compose up -d db` (crea roles con las contraseñas del `.env`).
4. `docker compose exec -T db pg_restore -U postgres -d tabi --clean --if-exists --no-owner < tabi.dump`; luego `docker compose up -d`.
5. Verificar `/health`, `tabi-admin findings` y el feed firmado (`scripts/smoke_api_tf.py`).

## Pendientes
1. ~~DNS~~: registro A `tabi.thinksapp.cl` → `64.176.30.94` (TTL 3600) creado el 2026-12-09 en el Zone Editor del cPanel de Hostingnet (`cpanel.thinksapp.cl`). Caddy activo. Verificado: `/health` 200; `/v1/tf/actions` sin firma 401; `/v1/admin/*`, `/docs` y `/` 404; HSTS activo; sin encabezado `Server`. HTTP/3 no está disponible (UFW no abre 443/udp), sin impacto.
2. ~~Respaldo cifrado fuera de la VM~~: hecho el 2026-12-10 (ver "Respaldo y restauración").
3. ~~Desactivar la API key de Vultr~~: desactivada el 2026-12-08 (Vultr la rechaza con 401) y archivo local borrado.
