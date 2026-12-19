# DocChat production deployment on Oracle Cloud

**Deployment record · 19 December 2026 · Frankfurt (`eu-frankfurt-1`)**

DocChat went live on a single AMD E5 VM after Oracle reported no Ampere A1 capacity across all three availability domains. The operator signed in, uploaded a PDF and received answers. The backup service wrote two PostgreSQL dumps to Object Storage.

> **For an existing deployment**, start at [Live checks](#8-live-checks). Repeating first-time setup can change credentials, publish a new image or replace infrastructure. The commands below reconstruct the session with reusable variables and safety checks. Run one section at a time.

| Decision | What happened |
|---|---|
| Infrastructure | OCI only. The AWS module was reserved for CI planning. No AWS apply. |
| Compute | `VM.Standard.E5.Flex` in AD-1, 2 OCPUs, 4 vCPUs, 12 GB RAM, 50 GB boot volume, Ubuntu 24.04 x86_64 target |
| Funding | The console showed €250 total trial credits for 19 Dec 2026 through 17 Jan 2027. The remaining balance was not displayed. |
| Cost | E5 is billable. The 30-day compute estimate was €56.25 at the rates checked during setup. This excludes storage, traffic and other charges. No Pay As You Go upgrade was reported. |
| Delivery | GitHub Actions → GHCR → SSH → Docker Compose in `/opt/docchat`. Traefik handles HTTPS. |
| Recovery | Nightly PostgreSQL dumps, private OCI bucket, seven-day deletion policy. A restore to a scratch database was attempted. See [restore evidence](#11-restore-rehearsal). |

**Before trial expiry**, decide whether to migrate or keep a paid environment. A1 was the intended free target. Moving from x86_64 to ARM64 may replace the VM. Preserve application files, database backups, monitoring data and credentials before any migration. Changing a Terraform variable alone does not migrate data.

**How to read this record.** Each step is labelled by what the evidence supports:

| Label | Meaning |
|---|---|
| **Verified** | Executed during the deployment and confirmed by output or by the operator |
| **Recommended** | Suggested configuration; the final saved state was not captured |
| **Optional** | Not required for the service to run; not done unless stated |
| **Unresolved** | Known gap at the time of writing. Collected in [Known limitations](#12-known-limitations-and-open-items) |

Procedures for repeat use live in [SETUP_STEPS.md](SETUP_STEPS.md) (first-time setup) and
[RUNBOOK.md](RUNBOOK.md) (day-2 operations). This document records what actually happened.

## 1. Starting point and local tools

The original handoff reported passing local stack tests, image builds, offline Terraform plans, cloud-init validation and a local deployment/rollback rehearsal. The steps below cover the account setup and real deployment that followed.

Run local commands from the repository root on macOS. Use a private terminal. Keep environment files, state, plan files, SSH keys and database dumps out of Git, chat transcripts and CI logs. The examples assume Bash or zsh, Homebrew, Python 3, Terraform, GitHub CLI, jq, OpenSSH and dig.

```bash
cd ~/docchat-production
umask 077
REPO="$(gh repo view --json nameWithOwner --jq .nameWithOwner)"
REGION=eu-frankfurt-1
SUBDOMAIN=docchat-production
DOMAIN="$SUBDOMAIN.duckdns.org"
printf 'Check repository and domain: %s %s\n' "$REPO" "$DOMAIN"
```

Use your own repository and registered DuckDNS label for another deployment. Re-establish these variables in a new shell. The deployment used the public GHCR image for the repository.

## 2. Gemini, DNS and the Oracle account

1. Create a key in [Google AI Studio](https://aistudio.google.com/apikey). Save it privately for section 6. This deployment used `gemini-3.5-flash-lite` via `LLM_MODEL`, overriding the repository default `gemini-2.5-flash` (`app/llm.py`). Confirm availability before reusing it. An empty key selects mock mode.
2. Register the subdomain at [DuckDNS](https://www.duckdns.org/). Keep the account token private. The initial IP may be the workstation's address. Cloud-init configures the VM to update it.
3. Sign up at [Oracle Cloud](https://www.oracle.com/cloud/free/), complete payment verification and choose the home region carefully. Frankfurt offered three availability domains. Always Free compute is tied to the home region.
4. In the OCI console, check **Cost Management → Overview → FinOps Hub → Active subscriptions**. Record the actual credit allocation, expiry and usage. An empty cost report does not prove the full balance remains.

**Incident during setup.** A formatting diff printed the gitignored variables file, including the DuckDNS token. The operator later confirmed rotation. If this happens again, open the account menu beside the DuckDNS email and choose **Recreate token**. Update every DNS updater and the local variables, discard stale plans and generate a fresh plan. On an existing VM the updater reads the token from `/etc/docchat/duckdns.env` (root-only, written once by cloud-init). Terraform ignores later `user_data` changes, so a tfvars edit alone does not reach the VM: edit that file with `sudo`, then run `sudo systemctl start duckdns.service` and check `journalctl -t duckdns`. Avoid running formatting diffs on secret files; run `terraform fmt -check` on `.tf` files only.

## 3. OCI API and SSH keys

In the OCI profile, open **User settings / My profile → API keys → Add API key**. Generate the pair, download the private PEM and select **Add**. Save the configuration preview locally. Keep any existing OCI profiles.

```bash
mkdir -p ~/.oci ~/.ssh
chmod 700 ~/.oci ~/.ssh
# Replace the example filename with the downloaded PEM filename.
mv -i "$HOME/Downloads/REPLACE_WITH_DOWNLOADED_KEY.pem" ~/.oci/oci_api_key.pem
chmod 600 ~/.oci/oci_api_key.pem
nano ~/.oci/config
chmod 600 ~/.oci/config
```

The `[DEFAULT]` profile must contain `user`, `tenancy`, `fingerprint`, `region` and `key_file`. Set `key_file` to the absolute path of the PEM. The OCI CLI was initially missing, so it was installed with Homebrew.

```bash
command -v oci >/dev/null || brew install oci-cli
oci --version
oci iam availability-domain list --region "$REGION" --query 'data[].name' --output table
TENANCY_OCID="$(python3 -c 'import configparser,os; c=configparser.ConfigParser(); c.read(os.path.expanduser("~/.oci/config")); print(c["DEFAULT"]["tenancy"])')"
```

The account returned three Frankfurt ADs. Their prefixes are tenancy-specific. Keep three identities separate.

| Local private key | Purpose |
|---|---|
| `~/.oci/oci_api_key.pem` | Terraform and OCI API signing |
| `~/.ssh/id_ed25519` | Personal SSH access as `ubuntu` |
| `~/.ssh/docchat_deploy` | GitHub Actions access as `deploy` |

```bash
ls -l ~/.ssh/id_ed25519.pub
if [ ! -e ~/.ssh/docchat_deploy ] && [ ! -e ~/.ssh/docchat_deploy.pub ]; then
  ssh-keygen -t ed25519 -N "" -C github-actions-deploy -f ~/.ssh/docchat_deploy
fi
ls -l ~/.ssh/docchat_deploy*
```

The personal key already existed. Only SSH **public** keys go in Terraform. Keep private keys at mode `600`.

## 4. Terraform and the A1 capacity incident

### First plan

```bash
git check-ignore -v infra/oci/terraform.tfvars
cp -n infra/oci/terraform.tfvars.example infra/oci/terraform.tfvars
chmod 600 infra/oci/terraform.tfvars
nano infra/oci/terraform.tfvars
```

Confirm ignore coverage before saving credentials. The original setup populated these values from local files and a hidden token prompt. Use an editor or equivalent local automation.

| Terraform variable | Source |
|---|---|
| `tenancy_ocid`, `user_ocid`, `fingerprint` | OCI profile fields `tenancy`, `user`, `fingerprint` |
| `private_key_path`, `region` | Absolute PEM path and `eu-frankfurt-1` |
| `ssh_public_key`, `deploy_ssh_public_key` | Full lines from the two SSH `.pub` files |
| `duckdns_subdomain`, `duckdns_token` | Label only and current account token |
| `image_ocid` | Leave empty for shape-compatible Ubuntu image lookup |

```bash
make oci-plan
```

The initial plan was **10 additions, 0 changes, 0 destroys**. The first manual `terraform -chdir=infra/oci apply` created the VCN, internet gateway, route table, security list, public subnet and private backup bucket. The VM failed with `500-InternalError, Out of host capacity`. Terraform retained the six resources. Do not destroy them or delete the state to retry.

The VCN used `10.0.0.0/16` and the public subnet used `10.0.1.0/24`. TCP 80, 443 and 22 were open to the internet. SSH was still public at handoff. The security list also allowed ICMP type 3 code 4.

### Diagnose capacity before retrying

With no VM yet, manual attempts using `-var="availability_domain_number=2"` and then `3` returned the same capacity error. Each plan still had four additions. The automatic retry script was avoided because it rotates ADs and auto-approves new plans. Never use that loop to move an existing VM.

```bash
oci iam availability-domain list --region "$REGION" --query 'data[].name' --output json |
jq -r '.[]' | while IFS= read -r ad; do
  printf '\n%s\n' "$ad"
  oci compute compute-capacity-report create --region "$REGION" \
    --compartment-id "$TENANCY_OCID" --availability-domain "$ad" \
    --shape-availabilities '[
      {"instanceShape":"VM.Standard.A1.Flex","instanceShapeConfig":{"ocpus":2,"memoryInGBs":12}},
      {"instanceShape":"VM.Standard.E4.Flex","instanceShapeConfig":{"ocpus":2,"memoryInGBs":12}},
      {"instanceShape":"VM.Standard.E5.Flex","instanceShapeConfig":{"ocpus":2,"memoryInGBs":12}},
      {"instanceShape":"VM.Standard3.Flex","instanceShapeConfig":{"ocpus":2,"memoryInGBs":12}}
    ]' --query 'data."shape-availabilities"[*].{Shape:"instance-shape",Status:"availability-status"}' --output table
done
```

| Shape tested | Frankfurt AD-1, AD-2 and AD-3 at the time |
|---|---|
| A1, 2 OCPUs / 12 GB and separate 1 OCPU / 6 GB check | Out of host capacity |
| E4, 2 OCPUs / 12 GB | Out of host capacity |
| E5 and Intel Standard3, each 2 OCPUs / 12 GB | Available |

Reports describe the moment of the check. They do not reserve a host. A five-minute capacity monitor was proposed, with no evidence it was enabled.

### Switch to E5 with the existing state

The local OCI module was adapted to select `instance_shape`, defaulting to A1, while preserving resource addresses. At deployment time these were local edits and the remote branch was not confirmed to contain them. They have since been committed to `main` (commit `cbb71d0`: `instance_shape` variable, 2 OCPU / 12 GB caps, and [SETUP_STEPS §4b](SETUP_STEPS.md#4b-temporary-fallback-amd64-vmstandarde5flex-billable)). Check that the Ubuntu data source filters by the selected shape, cloud-init supports x86_64, and CD builds `linux/amd64,linux/arm64`. Offline checks covered both shapes at 2/12 and rejected 4 OCPUs or 24 GB in the modified project.

Use these **billable trial settings** in the ignored variables file only if deliberately choosing E5.

```hcl
instance_shape             = "VM.Standard.E5.Flex"
availability_domain_number = 1
ocpus                      = 2
memory_gb                  = 12
```

```bash
terraform -chdir=infra/oci validate
terraform -chdir=infra/oci plan -out=e5.tfplan
terraform -chdir=infra/oci show -json e5.tfplan | jq '
  .resource_changes[] | select(.address=="oci_core_instance.app") |
  .change.after | {shape,availability_domain,ocpus:.shape_config[0].ocpus,
  memory_gb:.shape_config[0].memory_in_gbs,boot_gb:.source_details[0].boot_volume_size_in_gbs}'
```

Never print raw plan JSON. Keep the plan private. After the partial apply, the four additions were the VM, dynamic group, backup IAM policy and object lifecycle policy. The operator confirmed AD-1, E5, 2 OCPUs, 12 GB RAM and 50 GB disk. Stop on unexpected changes, replacements or deletes. A saved plan applies immediately without another prompt.

```bash
# One-time provisioning only, after review
terraform -chdir=infra/oci apply e5.tfplan
```

Observed result: **4 added, 0 changed, 0 destroyed**. The six existing resources remained in place.

## 5. Verify the VM and DNS

Set these local variables after provisioning. Reuse them for the remaining sections. Retrieve only the required Terraform outputs.

```bash
VM_IP="$(terraform -chdir=infra/oci output -raw public_ip)"
BUCKET="$(terraform -chdir=infra/oci output -json backup_bucket | jq -r .name)"
NS="$(terraform -chdir=infra/oci output -json backup_bucket | jq -r .namespace)"
KEY="$HOME/.ssh/docchat_deploy"
APP="deploy@$VM_IP"
ADMIN="ubuntu@$VM_IP"
```

Compare the SSH ED25519 fingerprint with the boot output in **Compute → Instances → docchat-vm → Console history** before trusting the host. On a mismatch stop and investigate. The operator confirmed the fingerprint before configuring GitHub.

```bash
ssh -i ~/.ssh/id_ed25519 "$ADMIN" 'cloud-init status --wait'
ssh "$ADMIN" 'uname -m; nproc; free -h; df -h /; sudo docker --version; sudo docker compose version; sudo systemctl is-active fail2ban; id deploy'
for name in "$DOMAIN" "grafana.$DOMAIN" "status.$DOMAIN"; do
  printf '%s ' "$name"
  dig +short "$name" A
done
ssh -o IdentitiesOnly=yes -i "$KEY" "$APP" \
  'whoami && docker ps && ls -ld /opt/docchat && test -w /opt/docchat && echo writable'
```

Cloud-init printed dots while running. The VM reported x86_64, four CPUs, 11 GiB visible RAM, a 48 GB root filesystem, Docker 29.10.2, Compose v5.8.1 and active Fail2ban. All three names resolved to the VM. The deploy account could run Docker without sudo and write to the application directory. Treat its key as highly privileged.

## 6. Configure GitHub Actions and the production environment

### GitHub settings

The repository owner ran these commands locally. Confirm the target repository first. The known-hosts entry must come from the verified VM. A public GHCR image required no pull token.

```bash
gh auth status
gh repo view "$REPO" --json nameWithOwner,visibility
ssh-keygen -F "$VM_IP" -f ~/.ssh/known_hosts -l
```

```bash
gh secret set DEPLOY_HOST --repo "$REPO" --body "$VM_IP"
gh secret set DEPLOY_USER --repo "$REPO" --body deploy
gh variable set DEPLOY_DOMAIN --repo "$REPO" --body "$DOMAIN"
known="$(ssh-keygen -F "$VM_IP" -f ~/.ssh/known_hosts | awk '$2=="ssh-ed25519"')"
if [ -n "$known" ]; then
  printf '%s\n' "$known" | gh secret set DEPLOY_KNOWN_HOSTS --repo "$REPO"
else
  echo "Missing verified ED25519 entry. Stop before deployment."
fi
gh secret set DEPLOY_SSH_KEY --repo "$REPO" < "$KEY"
gh secret list --repo "$REPO"
gh variable list --repo "$REPO"
```

Confirm four secret names and one variable. The workflow gate only tests host, key and domain. An absent known-hosts secret triggers a first-use fallback, so check it separately.

### Generate credentials once on the Mac

The deployment used `.env.production.example` as the field list. Keep a protected copy of the generated file. Regenerating credentials against an initialized database can break access. This local example reads the API key without terminal echo and refuses to overwrite an existing file.

```bash
export DOMAIN
python3 <<'PY'
import getpass, os, re, secrets
from pathlib import Path
os.umask(0o077)
folder = Path.home() / ".docchat"
folder.mkdir(mode=0o700, exist_ok=True)
folder.chmod(0o700)
target = folder / "production.env"
if target.exists():
    raise SystemExit("Existing environment preserved")
domain = os.environ["DOMAIN"]
if not re.fullmatch(r"[a-zA-Z0-9-]+\.duckdns\.org", domain):
    raise SystemExit("Check DOMAIN")
with open("/dev/tty") as tty:
    print("ACME contact email: ", end="", flush=True)
    email = tty.readline().strip()
key = getpass.getpass("Gemini API key: ").strip()
if not re.fullmatch(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", email):
    raise SystemExit("Check email")
if not re.fullmatch(r"[A-Za-z0-9._-]+", key):
    raise SystemExit("Check key")
values = dict(DOMAIN=domain, ACME_EMAIL=email, POSTGRES_USER="docchat",
    POSTGRES_DB="docchat", POSTGRES_PASSWORD=secrets.token_hex(24),
    ADMIN_PASSWORD=secrets.token_urlsafe(24), SESSION_SECRET=secrets.token_hex(32),
    LLM_PROVIDER="gemini", LLM_MODEL="gemini-3.5-flash-lite", GEMINI_API_KEY=key,  # gitleaks:allow (variable, not a secret)
    ANTHROPIC_API_KEY="", OPENAI_API_KEY="", MAX_UPLOAD_MB="10",
    RATE_LIMIT="30/minute", LOGIN_RATE_LIMIT="5/minute", LOG_LEVEL="INFO",
    GRAFANA_ADMIN_PASSWORD=secrets.token_urlsafe(24))
with target.open("x") as f:
    for name, value in values.items():
        f.write(f"{name}={value}\n")
print("Created", target)
PY
```

The ACME email is a contact address for certificate registration. Grafana's password enables the monitoring overlay in this project. The other two provider keys were intentionally empty.

### Install the environment on the VM

Run once. The temporary file is private and the final hard link fails if `.env` already exists. The check prints names only.

```bash
ssh -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -i "$KEY" "$APP" '
  set -eu
  umask 077
  cd /opt/docchat
  tmp=$(mktemp .env.tmp.XXXXXX)
  trap "rm -f $tmp" EXIT
  cat > "$tmp"
  test -s "$tmp"
  chmod 600 "$tmp"
  ln -T "$tmp" .env
  ls -l .env
  cut -d= -f1 .env
' < ~/.docchat/production.env
```

The observed server file was owned by `deploy:deploy` with mode `600` and all 17 expected variables. The application passwords and Gemini key stayed in the environment file.

## 7. First deployment

Inspect `.github/workflows/cd.yml`. The manual trigger requires no inputs. The owner ran it against `main`. Local uncommitted changes do not travel with the workflow.

```bash
gh workflow view cd.yml --repo "$REPO" --yaml
gh workflow run cd.yml --repo "$REPO" --ref main
gh run watch --repo "$REPO"
```

Select the new CD run. Confirm **Deploy to OCI VM** actually ran. A successful build can coexist with a skipped deployment.

1. CI gates run alongside a deployment configuration check.
2. Buildx publishes amd64 and arm64 images to GHCR with the commit SHA and `main` tags, provenance and SBOM.
3. The runner configures SSH and transfers Compose files, scripts and monitoring configuration to `/opt/docchat`. The server keeps its own `.env`.
4. `scripts/deploy.sh` receives the SHA for migrations and readiness checks.
5. The external check tries the HTTPS `/readyz` endpoint up to 20 times and looks for the deployed SHA in the response. On external failure after a successful server deployment, the workflow invokes rollback. The first release may have no prior version to restore.

## 8. Live checks

Claim the Uptime Kuma administrator account immediately when the setup page becomes reachable. Then test the application with non-sensitive sample data.

| Endpoint | Check |
|---|---|
| [DocChat](https://docchat-production.duckdns.org) | Sign in, upload a PDF, wait for processing, ask a document-specific question in English and Arabic. Compare the answers with the source. |
| [Readiness](https://docchat-production.duckdns.org/readyz) | Confirm successful HTTPS response, status and deployed version. |
| [Grafana](https://grafana.docchat-production.duckdns.org) | Sign in as `admin` and check data sources and recent samples. Dashboard results were not captured. |
| [Uptime Kuma](https://status.docchat-production.duckdns.org) | Check the monitor state and heartbeat history. |

```bash
curl -fsS --max-time 10 "https://$DOMAIN/readyz" | jq '{status,version}'
ssh -i "$KEY" "$APP" 'docker ps --format "table {{.Names}}\t{{.Status}}\t{{.Image}}"'
```

On macOS, copy one credential at a time. `pbcopy` produces no terminal output. Paste with Command+V and clear the clipboard afterwards.

```bash
grep '^ADMIN_PASSWORD=' ~/.docchat/production.env | cut -d= -f2- | tr -d '\n' | pbcopy
# Run separately for Grafana
grep '^GRAFANA_ADMIN_PASSWORD=' ~/.docchat/production.env | cut -d= -f2- | tr -d '\n' | pbcopy
# Clear after use
pbcopy < /dev/null
```

The operator confirmed application login and successful PDF chat. That exercise did not independently verify the exact model used or test a failed deployment.

## 9. Uptime Kuma setup

The setup page offered Embedded MariaDB, external MariaDB/MySQL and SQLite. SQLite was recommended for this single-host setup. Create a unique administrator password. Verify the Kuma data volume survives a redeployment.

The following were the recommended health check settings. The final saved monitor status was not recorded.

| Field | Value |
|---|---|
| Type and name | HTTP(s) – Keyword · DocChat Production - Health Check |
| URL | `https://docchat-production.duckdns.org/readyz` |
| Keyword | `"status":"ok"`. This matches exactly: `/readyz` returns compact JSON with no spaces after colons (Starlette `JSONResponse`) |
| Interval / retries / retry interval / timeout | 60 seconds / 3 / 20 seconds / 10 seconds |
| Resend after consecutive failures | 15 |
| Status codes / redirects | 200–299 / 0 |
| TLS verification / certificate expiry notification | Verify TLS / enabled |
| Domain expiry, cachebuster, inverted mode | Disabled |
| Authentication / IP family | None / Auto Select |

The optional **nightly backup** Push monitor was skipped. Its proposed interval was 90,000 seconds (25 hours). No notification channel or successful push was confirmed. A monitor running on the application VM cannot independently alert on total host loss.

## 10. Verify backups

The operator checked the systemd schedule and manually started the service. The timer initially showed its next run on 20 December at 02:38:42 UTC, with no previous automatic run. Manual success does not establish that the timer has fired.

```bash
ssh "$ADMIN" 'sudo systemctl list-timers --all | grep docchat'
# Creates a fresh backup
ssh "$ADMIN" 'sudo systemctl start docchat-backup.service && sudo systemctl show docchat-backup.service -p Result -p ExecMainStatus'
oci os object list --namespace-name "$NS" --bucket-name "$BUCKET" \
  --prefix postgres/ --fields name,size,timeCreated --all \
  --query 'data[*].{File:name,Size:size,Created:"time-created"}' --output table
```

The service ran as `deploy`, used `/etc/docchat/backup.env` and exited with status 0. For failures, inspect `sudo journalctl -u docchat-backup.service -n 25 --no-pager` privately on the VM.

| Object observed in `docchat-backups` | Bytes |
|---|---:|
| `postgres/docchat-20261219T121543Z.dump` | 7,817 |
| `postgres/docchat-20261219T121953Z.dump` | 25,055 |

The larger dump was selected for the rehearsal. For a later test, choose a current object. The lifecycle rule deletes old objects after seven days. These dumps establish PostgreSQL backup coverage only.

## 11. Restore rehearsal

**Never use `--into-live --yes` for a test.** That mode stops the application and replaces the live database. The normal script also drops any existing `docchat_restore_check` database with FORCE. Run only one rehearsal at a time. The wrapper below refuses to start if that name is already in use. Use only a trusted dump from this deployment.

The first remote attempt stopped at `oci: command not found` before database creation. The deploy user's non-interactive PATH omitted the pipx executable directory. Adding it for the session fixed the lookup without reinstalling OCI CLI. Scheduled backups are unaffected: `docchat-backup.service` sets `PATH=/home/deploy/.local/bin:…` and loads `/etc/docchat/backup.env`. An interactive SSH session gets neither, so `--from-oci` needs both the PATH and the `OCI_*` variables, as in the wrapper below. Instance principal authentication avoids copying the workstation PEM to the host.

Run from the Mac using the variables from section 5. The example selects the latest object. To reproduce a specific test, replace `latest` with a verified key from the listing. The download is retained under `backups/downloaded/`. Check for an existing local copy before repeating the same download.

```bash
ssh -o IdentitiesOnly=yes -i "$KEY" "$APP" bash -s -- "$NS" "$BUCKET" <<'REMOTE'
set -euo pipefail
umask 077
cd /opt/docchat
export PATH="$HOME/.local/bin:$HOME/.local/share/pipx/venvs/oci-cli/bin:$PATH"
export OCI_NAMESPACE="$1" OCI_BUCKET="$2" OCI_CLI_AUTH=instance_principal
export COMPOSE_FILE=docker-compose.prod.yml
IMAGE_TAG=$(cat .deploy/current_tag)
export IMAGE_TAG
oci --version
command -v jq >/dev/null
exists=$(docker compose exec -T db sh -c \
  'psql -U "$POSTGRES_USER" -d postgres -tA -v ON_ERROR_STOP=1' <<'SQL'
SELECT count(*) FROM pg_database WHERE datname = 'docchat_restore_check';
SQL
)
if [[ "$exists" != 0 ]]; then
  echo "Scratch database exists or check failed. Stopping."
  exit 1
fi
bash scripts/restore.sh --from-oci latest
REMOTE
```

**Evidence to retain**

- Confirm `restore rehearsal OK (scratch database dropped)` and `RESTORE_RESULT documents=… chunks=… schema=…`.
- Check the expected document and chunk counts, a nonempty schema revision and embeddings for every chunk. The script's equality check also passes when both counts are zero. For the populated sample, expect nonzero counts.
- If a restore fails after creating the scratch database, inspect it before rerunning. The script drops it automatically only after successful verification.

The operator reported success after the PATH correction. The final row counts and cleanup message were not shared, so the recorded evidence confirms upload but does not independently establish a complete restore.

## 12. Known limitations and open items

Status at the time of writing. Tick items off here as they are resolved.

| Item | Status |
|---|---|
| Compute runs on billable E5 against trial credits ending 17 Jan 2027 | **Unresolved**: migrate to A1 or decommission first ([SETUP_STEPS §4b](SETUP_STEPS.md#4b-temporary-fallback-amd64-vmstandarde5flex-billable)) |
| SSH (TCP 22) open to `0.0.0.0/0` | **Unresolved**: key-only with fail2ban; narrow `ssh_allowed_cidr` if runners allow |
| Nightly timer has not yet fired automatically; only manual runs verified | **Unresolved**: check `systemctl list-timers` after the first night |
| Restore rehearsal row counts and cleanup message not captured | **Unresolved**: repeat [section 11](#11-restore-rehearsal) and keep the evidence |
| Uptime Kuma health monitor saved state, notification channel and backup push monitor | **Unresolved / Optional**: not confirmed |
| Kuma runs on the same VM and cannot alert on total host loss | **Known limitation**: add an external monitor if needed |
| Grafana dashboard results not captured | **Unresolved** |
| Exact LLM model in use not independently verified; failed deploy and rollback not exercised in production | **Unresolved**: rollback was only rehearsed locally |
| A1 capacity monitor proposed, not enabled | **Optional** |
| DuckDNS token exposed in a terminal diff | **Resolved**: token recreated (operator confirmed) |

## References

- Repository files: `docs/SETUP_STEPS.md`, `docs/RUNBOOK.md`, `infra/oci/`, `.env.production.example`, `.github/workflows/cd.yml`, `scripts/deploy.sh`, `scripts/backup.sh` and `scripts/restore.sh`.
- [Oracle Always Free resources](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm) · [OCI price list](https://www.oracle.com/fr/cloud/price-list/) · [Capacity report CLI](https://docs.oracle.com/en-us/iaas/tools/oci-cli/latest/oci_cli_docs/cmdref/compute/compute-capacity-report/create.html)
- [OCI instance principals](https://docs.oracle.com/en-us/iaas/Content/Identity/Tasks/callingservicesfrominstances.htm) · [DuckDNS FAQ](https://www.duckdns.org/faqs.jsp) · [GitHub CLI secrets](https://cli.github.com/manual/gh_secret_set) · [Gemini model lifecycle](https://ai.google.dev/gemini-api/docs/deprecations)
