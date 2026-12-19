#!/usr/bin/env bash
# Zero-surprise deploy of one image tag on the production VM, with automatic rollback.
#
#   ./deploy.sh <image-tag>     deploy a tag (normally the git SHA)
#   ./deploy.sh --rollback      redeploy the previously healthy tag
#   ./deploy.sh --status        show current / previous tags
#
# Steps: pull -> pre-deploy DB snapshot -> migrations -> recreate app -> readiness gate.
# If migrations or the readiness gate fail, the previous tag is restored and we exit non-zero.
#
# Migrations must be backward compatible (expand/contract): the previous release must keep working
# on the new schema, because rollback switches the app image back but does not downgrade the DB.
set -euo pipefail

# Lives in <app-dir>/scripts/; everything runs from <app-dir> (e.g. /opt/docchat).
cd "$(dirname "$0")/.."
COMPOSE=(docker compose -f docker-compose.prod.yml)
INFRA_SERVICES=(db traefik)
# Monitoring overlay is enabled once GRAFANA_ADMIN_PASSWORD is configured in .env.
if [[ -f docker-compose.monitoring.yml ]] && grep -qE '^GRAFANA_ADMIN_PASSWORD=.+' .env 2>/dev/null; then
  COMPOSE+=(-f docker-compose.monitoring.yml)
  INFRA_SERVICES+=(prometheus grafana uptime-kuma)
fi
STATE_CURRENT=.deploy/current_tag
STATE_PREVIOUS=.deploy/previous_tag
HISTORY=.deploy/history.log
HEALTH_TIMEOUT_S=${HEALTH_TIMEOUT_S:-90}
mkdir -p .deploy backups/pre-deploy

log() { printf '%s [deploy] %s\n' "$(date -u +%FT%TZ)" "$*"; }
die() { log "ERROR: $*"; exit 1; }

current_tag()  { cat "$STATE_CURRENT" 2>/dev/null || true; }
previous_tag() { cat "$STATE_PREVIOUS" 2>/dev/null || true; }

wait_ready() {
  local deadline=$((SECONDS + HEALTH_TIMEOUT_S))
  while ((SECONDS < deadline)); do
    if "${COMPOSE[@]}" exec -T app python -c \
      "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/readyz', timeout=3).status == 200 else 1)" \
      >/dev/null 2>&1; then
      return 0
    fi
    sleep 3
  done
  return 1
}

switch_to() {
  local tag=$1
  IMAGE_TAG=$tag "${COMPOSE[@]}" up -d --no-deps --wait --wait-timeout 120 app || true
}

rollback() {
  local prev
  prev=$(current_tag)
  [[ -n "$prev" ]] || die "no known-good tag to roll back to"
  log "rolling back app to $prev"
  switch_to "$prev"
  wait_ready || die "rollback to $prev is ALSO unhealthy — manual intervention needed (see RUNBOOK)"
  log "rollback complete: running $prev"
  echo "$(date -u +%FT%TZ) rollback-to $prev" >>"$HISTORY"
}

snapshot_db() {
  local f
  f="backups/pre-deploy/$(date -u +%Y%m%dT%H%M%SZ).dump"
  log "pre-deploy snapshot -> $f"
  # shellcheck disable=SC2016
  "${COMPOSE[@]}" exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' >"$f"
  # keep the 5 most recent pre-deploy snapshots
  find backups/pre-deploy -name '*.dump' | sort -r | tail -n +6 | xargs -r rm -f
}

deploy() {
  local tag=$1 migrate=${2:-yes}
  [[ "$tag" =~ ^[A-Za-z0-9._-]{1,128}$ ]] || die "invalid tag: $tag"
  log "deploying $tag (current: $(current_tag || echo none))"

  export IMAGE_TAG=$tag
  if [[ "${PULL:-yes}" == yes ]]; then
    "${COMPOSE[@]}" pull --quiet app
  fi
  "${COMPOSE[@]}" up -d --wait --remove-orphans "${INFRA_SERVICES[@]}"

  if [[ -n "$(current_tag)" ]]; then
    snapshot_db
  fi

  if [[ "$migrate" != "yes" ]]; then
    log "skipping migrations (rollback: older image does not know newer revisions)"
  elif ! { log "running migrations"; "${COMPOSE[@]}" run --rm --no-deps app alembic upgrade head; }; then
    log "migrations failed (transaction rolled back); app left on $(current_tag)"
    exit 1
  fi

  log "starting app $tag"
  switch_to "$tag"
  if ! wait_ready; then
    log "readiness gate failed for $tag"
    "${COMPOSE[@]}" logs --tail 50 app || true
    if [[ -n "$(current_tag)" ]]; then rollback; fi
    exit 1
  fi

  if [[ "$(current_tag)" != "$tag" ]]; then
    current_tag >"$STATE_PREVIOUS"
  fi
  echo "$tag" >"$STATE_CURRENT"
  echo "$(date -u +%FT%TZ) deployed $tag" >>"$HISTORY"
  docker image prune -af --filter "until=168h" >/dev/null 2>&1 || true
  log "deploy OK: $tag"
}

case "${1:-}" in
  --rollback)
    prev=$(previous_tag)
    [[ -n "$prev" ]] || die "no previous tag recorded"
    deploy "$prev" no-migrate
    ;;
  --status)
    echo "current:  $(current_tag)"
    echo "previous: $(previous_tag)"
    tail -n 10 "$HISTORY" 2>/dev/null || true
    ;;
  "" | -h | --help)
    sed -n '2,12p' "$0"
    ;;
  *)
    deploy "$1"
    ;;
esac
