#!/usr/bin/env bash
# End-to-end backup/restore drill against the LOCAL compose stack (also run in CI):
#   seed data via the API -> backup.sh -> restore.sh into a scratch DB -> compare row counts.
set -euo pipefail

cd "$(dirname "$0")/.."
export COMPOSE_FILE=docker-compose.yml
unset OCI_BUCKET OCI_NAMESPACE BACKUP_HEARTBEAT_URL
BASE=${BASE_URL:-http://localhost:8000}
AUTH=()
if [[ -n "${ADMIN_PASSWORD:-}" ]]; then AUTH=(-H "Authorization: Bearer $ADMIN_PASSWORD"); fi

echo "==> starting stack"
docker compose up -d --build --wait

echo "==> seeding a document"
curl -fsS ${AUTH[@]+"${AUTH[@]}"} -F "file=@samples/platform-handbook.pdf;type=application/pdf" \
  "$BASE/api/documents" >/dev/null

# shellcheck disable=SC2016
count() { docker compose exec -T db sh -c "psql -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -tA -c 'SELECT count(*) FROM $1'"; }
want_docs=$(count documents)
want_chunks=$(count chunks)
echo "    live: documents=$want_docs chunks=$want_chunks"
[[ "$want_chunks" -gt 0 ]] || { echo "seed failed"; exit 1; }

echo "==> backup"
scripts/backup.sh
dump=$(find backups/nightly -name 'docchat-*.dump' | sort | tail -n 1)

echo "==> restore rehearsal"
result=$(scripts/restore.sh "$dump" | tail -n 1)
echo "    $result"

if [[ "$result" == "RESTORE_RESULT documents=$want_docs chunks=$want_chunks "* ]]; then
  echo "PASS: backup/restore round-trip preserved $want_docs documents and $want_chunks chunks"
else
  echo "FAIL: expected documents=$want_docs chunks=$want_chunks"
  exit 1
fi
