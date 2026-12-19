#!/usr/bin/env bash
# Run `terraform plan` for a module with DUMMY credentials and inputs — no cloud account needed.
# Proves the configuration plans cleanly (CI + demo GIF). Nothing is created.
#
#   scripts/tf-plan-offline.sh oci
#   scripts/tf-plan-offline.sh aws
set -euo pipefail

module=${1:?usage: $0 oci|aws}
root="$(cd "$(dirname "$0")/.." && pwd)"
dir="$root/infra/$module"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

terraform -chdir="$dir" init -backend=false -input=false >/dev/null

case "$module" in
  oci)
    # Throwaway API key: the OCI provider needs a parseable PEM even though plan makes no API calls
    # when the AD / image / namespace lookups are bypassed with explicit values.
    openssl genrsa -out "$tmp/dummy.pem" 2048 2>/dev/null
    ssh-keygen -q -t ed25519 -N "" -f "$tmp/id" >/dev/null
    terraform -chdir="$dir" plan -input=false -lock=false -refresh=false \
      -var "tenancy_ocid=ocid1.tenancy.oc1..dummy" \
      -var "user_ocid=ocid1.user.oc1..dummy" \
      -var "fingerprint=00:00:00:00:00:00:00:00:00:00:00:00:00:00:00:00" \
      -var "private_key_path=$tmp/dummy.pem" \
      -var "region=eu-frankfurt-1" \
      -var "availability_domain=Uocm:EU-FRANKFURT-1-AD-1" \
      -var "image_ocid=ocid1.image.oc1.eu-frankfurt-1.dummy" \
      -var "object_storage_namespace=dummyns" \
      -var "ssh_public_key=$(cat "$tmp/id.pub")" \
      -var "deploy_ssh_public_key=$(cat "$tmp/id.pub")" \
      -var "duckdns_subdomain=docchat-demo" \
      -var "duckdns_token=00000000-0000-0000-0000-000000000000"
    ;;
  aws)
    # Provider runs with skip_* flags and fake keys (mock_credentials=true): no AWS API calls.
    AWS_ACCESS_KEY_ID=AKIADUMMYDUMMYDUMMY0 AWS_SECRET_ACCESS_KEY=dummy AWS_REGION=eu-central-1 \
      terraform -chdir="$dir" plan -input=false -lock=false -refresh=false \
      -var "mock_credentials=true" \
      -var "image=ghcr.io/samiselim/docchat-production:main" \
      -var "domain_name=docchat.example.com"
    ;;
  *)
    echo "unknown module: $module" >&2
    exit 2
    ;;
esac
