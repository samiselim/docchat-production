#!/usr/bin/env bash
# Upload scenarios against the PRODUCTION compose stack, locally:
# read-only app filesystem, 64 MB /tmp tmpfs, CPU/memory limits and the Traefik middlewares
# (including the 12 MB request-body limit), all exactly as in docker-compose.prod.yml.
#
#   scripts/test-prod-uploads.sh [image]          # default: builds docchat:upload-test
#   DOCCHAT_REAL_PDF=/path/to/file.pdf scripts/test-prod-uploads.sh   # also the real file
#
# Only the project/network names and host ports are changed (to avoid clashing with other
# stacks); Let's Encrypt is pointed at an unreachable URL, so Traefik serves its self-signed
# certificate. Throwaway secrets are generated; no real .env is read. Everything is removed on exit.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
IMAGE=${1:-}
WORK="$(mktemp -d)"
PROJECT=docchat-uploadtest
ADMIN_PW="upload-test-$(openssl rand -hex 8)"

# shellcheck disable=SC2329 # invoked by the EXIT trap below
cleanup() {
  [[ -n "${SAMPLER:-}" ]] && kill "$SAMPLER" 2>/dev/null || true
  (cd "$WORK" && docker compose -p "$PROJECT" down -v --remove-orphans >/dev/null 2>&1) || true
  rm -rf "$WORK"
}
trap cleanup EXIT

if [[ -z "$IMAGE" ]]; then
  IMAGE=docchat:upload-test
  docker build -q -t "$IMAGE" "$ROOT" >/dev/null
fi

sed -e "s/^name: docchat$/name: $PROJECT/" \
    -e 's/docchat_web/docchat_ut_web/g; s/docchat_internal/docchat_ut_internal/g' \
    -e 's/"80:80"/"127.0.0.1:18080:80"/; s/"443:443"/"127.0.0.1:18443:443"/' \
    "$ROOT/docker-compose.prod.yml" >"$WORK/docker-compose.prod.yml"
grep -q 'read_only: true' "$WORK/docker-compose.prod.yml"
grep -q 'maxRequestBodyBytes=12582912' "$WORK/docker-compose.prod.yml"

cat >"$WORK/.env" <<EOF
IMAGE_REPO=${IMAGE%%:*}
IMAGE_TAG=${IMAGE##*:}
DOMAIN=docchat.test
ACME_EMAIL=upload-test@example.invalid
ACME_CA_SERVER=https://127.0.0.1:9/directory
POSTGRES_PASSWORD=$(openssl rand -hex 16)
ADMIN_PASSWORD=$ADMIN_PW
SESSION_SECRET=$(openssl rand -hex 32)
LLM_PROVIDER=mock
GUEST_MODE_ENABLED=true
EOF
chmod 600 "$WORK/.env"

cd "$WORK"
DC=(docker compose -p "$PROJECT" -f docker-compose.prod.yml)
"${DC[@]}" up -d --wait db traefik >/dev/null
"${DC[@]}" run --rm --no-deps app alembic upgrade head >/dev/null 2>&1
"${DC[@]}" up -d --wait --wait-timeout 180 app >/dev/null
APP_ID="$("${DC[@]}" ps -q app)"
echo "app container: read_only=$(docker inspect -f '{{.HostConfig.ReadonlyRootfs}}' "$APP_ID")" \
  "tmpfs=$(docker inspect -f '{{json .HostConfig.Tmpfs}}' "$APP_ID")" \
  "memory_limit=$(( $(docker inspect -f '{{.HostConfig.Memory}}' "$APP_ID") / 1024 / 1024 )) MiB"

# Peak memory of the app container while the scenarios run (sampled every second).
: >"$WORK/mem"
( while true; do docker stats --no-stream --format '{{.MemUsage}}' "$APP_ID" >>"$WORK/mem" 2>/dev/null; sleep 1; done ) &
SAMPLER=$!

status=0
(cd "$ROOT" && BASE_URL=https://127.0.0.1:18443 HOST=docchat.test ADMIN_PASSWORD="$ADMIN_PW" \
  DOCCHAT_REAL_PDF="${DOCCHAT_REAL_PDF:-}" uv run python -m tests.prod_upload_check) || status=$?

kill "$SAMPLER" 2>/dev/null || true; wait "$SAMPLER" 2>/dev/null || true; SAMPLER=
peak=$(cut -d/ -f1 "$WORK/mem" | sed 's/ //g' | python3 -c '
import re, sys
units = {"B": 1, "KiB": 2**10, "MiB": 2**20, "GiB": 2**30}
vals = [float(m[1]) * units[m[2]] for line in sys.stdin if (m := re.match(r"([\d.]+)(\w+)", line))]
print(f"{max(vals) / 2**20:.0f} MiB" if vals else "n/a")')
echo "peak app memory during uploads: $peak (limit 2048 MiB)"
echo "app errors (level=error): $("${DC[@]}" logs --no-log-prefix app 2>&1 | grep -c '"level": "error"' || true)"
echo "HTTP 500 responses: $("${DC[@]}" logs --no-log-prefix app 2>&1 | grep -c '"status": 500' || true)"
exit "$status"
