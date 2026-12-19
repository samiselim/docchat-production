#!/usr/bin/env bash
# Nightly logical backup: pg_dump (custom format) -> local file -> OCI Object Storage.
# Run by the docchat-backup.timer systemd unit on the VM (see infra/oci/cloud-init.yaml.tftpl).
#
# Env (from /etc/docchat/backup.env on the VM):
#   OCI_NAMESPACE, OCI_BUCKET     upload target; if unset, keep the dump locally only
#   OCI_CLI_AUTH                  instance_principal on the VM (no keys on disk)
#   BACKUP_RETENTION_DAYS         default 7 (local + remote pruning; bucket lifecycle rule too)
#   BACKUP_HEARTBEAT_URL          optional Uptime Kuma "push" URL, pinged on success
#   COMPOSE_FILE                  default docker-compose.prod.yml
set -euo pipefail

cd "$(dirname "$0")/.."
export COMPOSE_FILE=${COMPOSE_FILE:-docker-compose.prod.yml}
# The prod compose file requires IMAGE_TAG even for `exec`; use the deployed one.
IMAGE_TAG=${IMAGE_TAG:-$(cat .deploy/current_tag 2>/dev/null || echo unused)}
export IMAGE_TAG
RETENTION=${BACKUP_RETENTION_DAYS:-7}
DIR=backups/nightly
PREFIX=postgres
mkdir -p "$DIR"

log() { printf '%s [backup] %s\n' "$(date -u +%FT%TZ)" "$*"; }

ts=$(date -u +%Y%m%dT%H%M%SZ)
file="$DIR/docchat-$ts.dump"
log "dumping database -> $file"
# shellcheck disable=SC2016  # expanded inside the db container
docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc --no-owner' >"$file.partial"
mv "$file.partial" "$file"

# A dump that pg_restore can't list is not a backup.
# shellcheck disable=SC2016
docker compose exec -T db sh -c 'pg_restore --list >/dev/null' <"$file"
size=$(wc -c <"$file" | tr -d ' ')
sha=$( (sha256sum "$file" 2>/dev/null || shasum -a 256 "$file") | cut -d' ' -f1)
log "dump verified: $size bytes sha256=$sha"

if [[ -n "${OCI_BUCKET:-}" && -n "${OCI_NAMESPACE:-}" ]]; then
  object="$PREFIX/$(basename "$file")"
  log "uploading to oci://$OCI_NAMESPACE/$OCI_BUCKET/$object"
  oci os object put --namespace "$OCI_NAMESPACE" --bucket-name "$OCI_BUCKET" \
    --name "$object" --file "$file" --metadata "{\"sha256\":\"$sha\"}" --force >/dev/null

  # Remote pruning (the bucket lifecycle rule does this too; belt and braces).
  cutoff=$(date -u -d "-$RETENTION days" +%FT%T 2>/dev/null || date -u -v-"$RETENTION"d +%FT%T)
  oci os object list --namespace "$OCI_NAMESPACE" --bucket-name "$OCI_BUCKET" \
    --prefix "$PREFIX/" --all --fields name,timeCreated 2>/dev/null \
    | jq -r --arg cutoff "$cutoff" '.data[]? | select(.["time-created"] < $cutoff) | .name' \
    | while read -r old; do
        log "pruning remote $old"
        oci os object delete --namespace "$OCI_NAMESPACE" --bucket-name "$OCI_BUCKET" \
          --object-name "$old" --force >/dev/null
      done
else
  log "OCI_BUCKET/OCI_NAMESPACE not set: local-only backup"
fi

# Local pruning
find "$DIR" -name 'docchat-*.dump' -mtime +"$RETENTION" -print -delete | sed 's/^/pruned local /'

if [[ -n "${BACKUP_HEARTBEAT_URL:-}" ]]; then
  curl -fsS --max-time 10 "$BACKUP_HEARTBEAT_URL?status=up&msg=backup-ok-$size-bytes" >/dev/null \
    || log "heartbeat ping failed (non-fatal)"
fi
log "backup complete: $file"
