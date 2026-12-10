#!/usr/bin/env bash
# =====================================================================
# TABI — Respaldo diario cifrado fuera de la VM (Backblaze B2).
#
# Contenido: pg_dump (formato custom) de la base `tabi`, roles globales
# (pg_dumpall --globals-only, sin contraseñas útiles fuera de .env) y el
# archivo /opt/tabi/.env (incluye TABI_SECRETS_KEY y contraseñas).
#
# Cifrado: age con la LLAVE PÚBLICA de /opt/tabi/respaldo/age.pub. La llave
# privada NO está en la VM (la custodia Francisco). Quien tome la VM o el bucket
# no puede leer los respaldos.
#
# Destino: b2:thinksapp-tabi-respaldos/tabi/<AAAA>/<MM>/tabi-<fecha>.tar.age
# con una llave de SOLO ESCRITURA limitada a ese bucket y al prefijo tabi/.
# El bucket aplica Object Lock (retención 30 días) y ciclo de vida (borra a los 32).
#
# Uso:  /opt/tabi/deploy/respaldo/respaldo.sh        (cron diario)
# Restauración: docs/04-servidor-produccion.md, sección "Respaldo y restauración".
# =====================================================================
set -euo pipefail
umask 077

BASE=/opt/tabi
DIR=$BASE/respaldo
LOG=$DIR/respaldo.log
TS=$(date -u +%Y%m%dT%H%M%SZ)

log() { printf '%s %s\n' "$(date -u +%FT%TZ)" "$*" >> "$LOG"; }
trap 'log "ERROR en la línea $LINENO"; rm -rf "${TMP:-/nonexistent}"' ERR

[ -s "$DIR/age.pub" ] || { log "falta age.pub"; exit 1; }
[ -s "$DIR/b2.env" ] || { log "falta b2.env"; exit 1; }
# shellcheck disable=SC1091
set -a; . "$DIR/b2.env"; set +a

TMP=$(mktemp -d "$DIR/tmp.XXXXXX")
cd "$BASE"

docker compose exec -T db sh -c 'pg_dump -U "${POSTGRES_USER:-postgres}" -Fc --no-owner tabi' > "$TMP/tabi.dump"
docker compose exec -T db sh -c 'pg_dumpall -U "${POSTGRES_USER:-postgres}" --globals-only --no-role-passwords' > "$TMP/globals.sql"
cp "$BASE/.env" "$TMP/env"
git_rev=$(cat "$BASE/.revision" 2>/dev/null || echo desconocida)
printf 'creado=%s\nhost=%s\nrevision=%s\n' "$TS" "$(hostname)" "$git_rev" > "$TMP/MANIFIESTO"
( cd "$TMP" && sha256sum tabi.dump globals.sql env MANIFIESTO > SHA256SUMS )

OUT="$DIR/tabi-$TS.tar.age"
tar -C "$TMP" -cf - MANIFIESTO SHA256SUMS tabi.dump globals.sql env | age -R "$DIR/age.pub" -o "$OUT"
rm -rf "$TMP"

DEST="tabi/$(date -u +%Y)/$(date -u +%m)/tabi-$TS.tar.age"
RCLONE_CONFIG_B2_TYPE=b2 RCLONE_CONFIG_B2_ACCOUNT="$B2_KEY_ID" RCLONE_CONFIG_B2_KEY="$B2_APP_KEY" \
  rclone copyto "$OUT" "b2:$B2_BUCKET/$DEST" --no-check-dest --b2-chunk-size 96M --retries 3 --quiet

log "OK $DEST $(stat -c %s "$OUT") bytes sha256=$(sha256sum "$OUT" | cut -c1-16)"
# Copia local solo de la última ejecución (por si B2 falla al día siguiente); también cifrada.
find "$DIR" -maxdepth 1 -name 'tabi-*.tar.age' ! -name "tabi-$TS.tar.age" -delete
