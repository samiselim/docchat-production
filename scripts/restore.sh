#!/usr/bin/env bash
# Restore a pg_dump (custom format) produced by backup.sh.
#
#   scripts/restore.sh --latest                         # newest local dump -> scratch DB, verify
#   scripts/restore.sh backups/nightly/docchat-X.dump   # given file -> scratch DB, verify
#   scripts/restore.sh --from-oci latest                # download newest object from OCI first
#   scripts/restore.sh --from-oci postgres/docchat-X.dump
#   scripts/restore.sh <source> --into-live --yes       # REPLACE the live database (stops app)
#
# Default target is a scratch database (docchat_restore_check): restoring is always safe to
# rehearse. Verification prints row counts and the schema revision, and fails on an empty restore.
set -euo pipefail

cd "$(dirname "$0")/.."
export COMPOSE_FILE=${COMPOSE_FILE:-docker-compose.prod.yml}
IMAGE_TAG=${IMAGE_TAG:-$(cat .deploy/current_tag 2>/dev/null || echo unused)}
export IMAGE_TAG
SCRATCH_DB=docchat_restore_check

log() { printf '%s [restore] %s\n' "$(date -u +%FT%TZ)" "$*"; }
die() { log "ERROR: $*"; exit 1; }
psql_db() { docker compose exec -T db sh -c "psql -v ON_ERROR_STOP=1 -U \"\$POSTGRES_USER\" -d $1 -tA"; }

source_arg=""
into_live=no
confirmed=no
oci_object=""
while (($#)); do
  case "$1" in
    --latest) source_arg=latest ;;
    --from-oci) oci_object=${2:?--from-oci needs an object name or 'latest'}; shift ;;
    --into-live) into_live=yes ;;
    --yes) confirmed=yes ;;
    -h | --help) sed -n '2,12p' "$0"; exit 0 ;;
    *) source_arg=$1 ;;
  esac
  shift
done

# ---------------------------------------------------------------- resolve the dump file
if [[ -n "$oci_object" ]]; then
  : "${OCI_NAMESPACE:?set OCI_NAMESPACE}" "${OCI_BUCKET:?set OCI_BUCKET}"
  if [[ "$oci_object" == latest ]]; then
    oci_object=$(oci os object list --namespace "$OCI_NAMESPACE" --bucket-name "$OCI_BUCKET" \
      --prefix postgres/ --all --fields name,timeCreated \
      | jq -r '.data | sort_by(.["time-created"]) | last | .name')
    [[ -n "$oci_object" && "$oci_object" != null ]] || die "no backups in bucket"
  fi
  mkdir -p backups/downloaded
  file="backups/downloaded/$(basename "$oci_object")"
  log "downloading $oci_object"
  oci os object get --namespace "$OCI_NAMESPACE" --bucket-name "$OCI_BUCKET" \
    --name "$oci_object" --file "$file" >/dev/null
elif [[ "$source_arg" == latest ]]; then
  # shellcheck disable=SC2012  # newest by mtime across nightly/ and pre-deploy/
  file=$(ls -1t backups/*/*.dump 2>/dev/null | head -n 1)
  [[ -n "$file" ]] || die "no local dumps under backups/"
else
  file=$source_arg
fi
[[ -f "$file" ]] || die "dump not found: $file"
log "using $file ($(wc -c <"$file" | tr -d ' ') bytes)"

# ---------------------------------------------------------------- choose target
if [[ "$into_live" == yes ]]; then
  [[ "$confirmed" == yes ]] || die "--into-live replaces production data; re-run with --yes"
  # shellcheck disable=SC2016
  target=$(docker compose exec -T db sh -c 'printf %s "$POSTGRES_DB"')
  log "stopping app to restore into LIVE database '$target'"
  docker compose stop app
else
  target=$SCRATCH_DB
fi

log "recreating database '$target'"
echo "DROP DATABASE IF EXISTS \"$target\" WITH (FORCE); CREATE DATABASE \"$target\";" | psql_db postgres >/dev/null

log "pg_restore -> $target"
docker compose exec -T db sh -c "pg_restore -U \"\$POSTGRES_USER\" -d $target --no-owner --exit-on-error" <"$file"

# ---------------------------------------------------------------- verify
docs=$(echo "SELECT count(*) FROM documents;" | psql_db "$target")
chunks=$(echo "SELECT count(*) FROM chunks;" | psql_db "$target")
embedded=$(echo "SELECT count(*) FROM chunks WHERE embedding IS NOT NULL;" | psql_db "$target")
rev=$(echo "SELECT version_num FROM alembic_version;" | psql_db "$target")
log "verify: documents=$docs chunks=$chunks embedded=$embedded schema=$rev"
[[ -n "$rev" ]] || die "restore has no alembic_version: not a docchat dump?"
[[ "$chunks" == "$embedded" ]] || die "some chunks lost their embeddings"

if [[ "$into_live" == yes ]]; then
  docker compose start app
  log "live restore complete; app restarted"
else
  echo "DROP DATABASE \"$target\" WITH (FORCE);" | psql_db postgres >/dev/null
  log "restore rehearsal OK (scratch database dropped)"
fi
# Machine-readable last line for scripts/tests.
echo "RESTORE_RESULT documents=$docs chunks=$chunks schema=$rev"
