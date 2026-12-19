#!/usr/bin/env bash
# `terraform apply` for infra/oci that survives "Out of host capacity" on Always Free A1.
#
# A1 capacity in popular regions is frequently exhausted. The API answers
# `500-InternalError, Out of host capacity` and a plain apply just fails. This script:
#   1. retries the apply with backoff,
#   2. rotates through availability domains (most regions have 1 AD; some have 3),
#   3. stops immediately on any *other* error (bad credentials, quota, syntax).
#
#   scripts/oci-apply-retry.sh                 # up to 60 attempts, 120 s apart
#   MAX_ATTEMPTS=500 SLEEP_S=300 scripts/oci-apply-retry.sh
#
# Tip: upgrading the tenancy to Pay-As-You-Go (still $0 inside Always Free limits) gets much
# better A1 availability. Set a budget alert at $1 if you do.
set -uo pipefail

dir="$(cd "$(dirname "$0")/../infra/oci" && pwd)"
MAX_ATTEMPTS=${MAX_ATTEMPTS:-60}
SLEEP_S=${SLEEP_S:-120}
AD_COUNT=${AD_COUNT:-3}
log="$(mktemp)"
trap 'rm -f "$log"' EXIT

terraform -chdir="$dir" init -input=false >/dev/null || exit 1

for ((attempt = 1; attempt <= MAX_ATTEMPTS; attempt++)); do
  ad=$(( (attempt - 1) % AD_COUNT + 1 ))
  echo "[$(date -u +%T)] attempt $attempt/$MAX_ATTEMPTS (availability_domain_number=$ad)"
  if terraform -chdir="$dir" apply -auto-approve -input=false \
       -var "availability_domain_number=$ad" 2>&1 | tee "$log"; then
    if ! grep -q "Error:" "$log"; then
      echo "apply succeeded"
      exit 0
    fi
  fi
  if grep -qiE "out of (host )?capacity" "$log"; then
    echo "out of capacity; retrying in ${SLEEP_S}s"
  elif grep -qiE "availability domain|index out of range|Invalid index" "$log"; then
    echo "AD $ad does not exist in this region; using AD_COUNT=1"
    AD_COUNT=1
  else
    echo "apply failed for a reason other than capacity; not retrying" >&2
    exit 1
  fi
  sleep "$SLEEP_S"
done

echo "gave up after $MAX_ATTEMPTS attempts" >&2
exit 1
