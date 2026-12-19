#!/usr/bin/env bash
# Upgrade / rollback drill with real containers on an isolated Docker network.
#
#   scripts/test-upgrade-compat.sh <previous-image> <new-image>
#
# 1. previous release: migrate a fresh Postgres, upload a PDF as admin
# 2. new release: alembic upgrade head, start with GUEST_MODE_ENABLED=false, verify admin data
# 3. new release with GUEST_MODE_ENABLED=true: demo initialised, guest session works, isolation
# 4. rollback: previous image on the migrated schema must be ready and still serve admin data
#
# Nothing outside the throwaway network/containers/volume is touched; all are removed on exit.
set -euo pipefail

PREV=${1:?usage: $0 <previous-image> <new-image>}
NEW=${2:?usage: $0 <previous-image> <new-image>}
ID="docchat-upgrade-$$"
NET="$ID-net"
DB="$ID-db"
APP="$ID-app"
PW="drill-admin-password"
SECRET="drill-session-secret-drill-session-secret-01"
DB_URL="postgresql+psycopg://docchat:docchat@$DB:5432/docchat"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PDF="$ROOT/samples/platform-handbook.pdf"

cleanup() {
  docker rm -f "$APP" "$DB" >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
}
trap cleanup EXIT

step() { printf '\n==> %s\n' "$*"; }
fail() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

run_app() { # image, guest_mode
  docker rm -f "$APP" >/dev/null 2>&1 || true
  docker run -d --name "$APP" --network "$NET" -p 127.0.0.1::8000 \
    -e DATABASE_URL="$DB_URL" -e ADMIN_PASSWORD="$PW" -e SESSION_SECRET="$SECRET" \
    -e LLM_PROVIDER=mock -e GUEST_MODE_ENABLED="$2" "$1" >/dev/null
  PORT=$(docker port "$APP" 8000/tcp | head -n1 | cut -d: -f2)
  for _ in $(seq 1 60); do
    if curl -fsS "http://127.0.0.1:$PORT/readyz" >/dev/null 2>&1; then return 0; fi
    sleep 1
  done
  docker logs --tail 30 "$APP"
  fail "$1 did not become ready"
}
api() { curl -fsS -H "Authorization: Bearer $PW" "http://127.0.0.1:$PORT$1" "${@:2}"; }
migrate() { docker run --rm --network "$NET" -e DATABASE_URL="$DB_URL" "$1" alembic upgrade head; }

docker network create "$NET" >/dev/null
docker run -d --name "$DB" --network "$NET" -e POSTGRES_USER=docchat -e POSTGRES_PASSWORD=docchat \
  -e POSTGRES_DB=docchat pgvector/pgvector:pg17 >/dev/null
for _ in $(seq 1 30); do docker exec "$DB" pg_isready -U docchat >/dev/null 2>&1 && break; sleep 1; done

step "previous release ($PREV): migrate + seed admin data"
migrate "$PREV"
run_app "$PREV" false
api /api/documents -F "file=@$PDF;type=application/pdf" >/dev/null
BEFORE=$(api /api/documents)
echo "    admin documents: $BEFORE"

step "new release ($NEW): migrate (deploy.sh runs exactly this) and start with guest mode OFF"
migrate "$NEW"
run_app "$NEW" false
READY=$(curl -fsS "http://127.0.0.1:$PORT/readyz")
echo "    readyz: $READY"
[[ "$(api /api/documents)" == "$BEFORE" ]] || fail "admin documents changed after upgrade"
CODE=$(curl -s -o /dev/null -w '%{http_code}' -X POST "http://127.0.0.1:$PORT/guest/start")
[[ "$CODE" == 404 ]] || fail "guest start should be 404 with guest mode off (got $CODE)"
echo "    admin data intact; guest endpoints disabled"

step "new release with GUEST_MODE_ENABLED=true (container recreated, same image)"
run_app "$NEW" true
JAR=$(mktemp)
curl -fsS -c "$JAR" -b "$JAR" -o /dev/null -X POST "http://127.0.0.1:$PORT/guest/start"
curl -fsS -c "$JAR" -b "$JAR" -o /dev/null -X POST "http://127.0.0.1:$PORT/guest/demo"
PAGE=$(curl -fsS -b "$JAR" "http://127.0.0.1:$PORT/")
grep -q "Guest Mode" <<<"$PAGE" || fail "guest workspace not rendered"
grep -q "Introduction to Kubernetes and DevOps" <<<"$PAGE" || fail "demo document missing"
grep -q "platform-handbook.pdf" <<<"$PAGE" && fail "guest can see admin document"
[[ "$(api /api/documents)" == "$BEFORE" ]] || fail "admin documents changed with guest mode on"
rm -f "$JAR"
echo "    guest session + demo OK; admin document invisible to guest; admin data intact"

step "rollback: previous image on the migrated schema (what deploy.sh --rollback does)"
run_app "$PREV" false
echo "    readyz: $(curl -fsS "http://127.0.0.1:$PORT/readyz")"
AFTER=$(api /api/documents)
grep -q "platform-handbook.pdf" <<<"$AFTER" || fail "admin document missing after rollback"
echo "    previous release ready; admin documents: $AFTER"
echo
echo "PASS: upgrade, guest enablement and rollback drill"
