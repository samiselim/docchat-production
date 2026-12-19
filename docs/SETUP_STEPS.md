# Manual setup steps (things that need your accounts)

Everything that could run without your credentials has been built and checked: the local stack,
tests, Docker images (pushed to GHCR by CI), `terraform validate`, offline `terraform plan` for
OCI and AWS, cloud-init schema validation, and a local deploy → rollback rehearsal. The steps below
need your accounts or create real cloud resources. Do them in order. Total time is about 45 minutes,
not counting OCI capacity waits.

> For what happened during the real first deployment (capacity diagnosis, E5 fallback, issues
> hit and their fixes), see [OCI_PRODUCTION_DEPLOYMENT.md](OCI_PRODUCTION_DEPLOYMENT.md).

> Cost: every step stays within free tiers (Oracle Cloud Always Free, DuckDNS, GHCR, GitHub
> Actions on a public repo, Gemini API free tier). The AWS module is **never applied**; it is
> planned in CI only.

---

## 1. Gemini API key (2 min)
1. Open <https://aistudio.google.com/apikey>, then click **Create API key**.
2. Keep it for step 6 (`GEMINI_API_KEY`). Without a key the app runs in mock mode.
3. Check the current free-tier model name. The default is `gemini-2.5-flash`. If Google has
   retired it, set `LLM_MODEL=<current flash model>` in `.env`.

## 2. DuckDNS (2 min)
1. Sign in at <https://www.duckdns.org> and create a subdomain, e.g. `docchat-yourname`.
2. Copy the account **token** for step 3.

## 3. Oracle Cloud: API key and Terraform variables (15 min)
1. Create an account at <https://www.oracle.com/cloud/free/> and choose your **home region**
   carefully: Always Free A1 instances must live there.
2. Console → Profile → **My profile → API keys → Add API key → Generate**. Download the
   private key to `~/.oci/oci_api_key.pem` (`chmod 600`). Copy the config snippet it shows
   (tenancy, user, fingerprint, region).
3. Create the CI deploy key (used only by GitHub Actions):
   ```bash
   ssh-keygen -t ed25519 -N "" -C github-actions-deploy -f ~/.ssh/docchat_deploy
   ```
4. Fill in the Terraform variables:
   ```bash
   cp infra/oci/terraform.tfvars.example infra/oci/terraform.tfvars   # gitignored
   # tenancy/user/fingerprint/region/private_key_path from step 2
   # ssh_public_key        = contents of ~/.ssh/id_ed25519.pub (your own key)
   # deploy_ssh_public_key = contents of ~/.ssh/docchat_deploy.pub
   # duckdns_subdomain / duckdns_token from step 2 above
   ```
5. Dry run: `make oci-plan`. Expect `Plan: 10 to add`.

## 4. Create the VM (`terraform apply`), which creates real resources (5 min up to hours)
```bash
make oci-apply        # = scripts/oci-apply-retry.sh
```
- **"Out of host capacity"** is normal for A1 in busy regions. The script retries every
  2 minutes (60 attempts by default) and rotates availability domains. For a long wait, run
  `MAX_ATTEMPTS=500 SLEEP_S=300 scripts/oci-apply-retry.sh` inside `tmux`.
- Upgrading the tenancy to **Pay-As-You-Go** makes A1 capacity much easier to get. You still
  pay $0 inside Always Free limits. Add a budget alert at $1 if you do.
- cloud-init needs about 5 minutes after the apply to install Docker, fail2ban and the timers.
  Check progress with `ssh ubuntu@<ip> cloud-init status --wait`.
- Note the outputs: `terraform -chdir=infra/oci output`.

### 4b. Temporary fallback: AMD64 `VM.Standard.E5.Flex` (billable)
If A1 stays out of capacity in every AD, the same module can create an AMD64 E5 VM instead.
Check which shapes have capacity first with the OCI capacity report
([how it was done](OCI_PRODUCTION_DEPLOYMENT.md#diagnose-capacity-before-retrying)).
The app images are multi-arch, the image lookup follows the shape, and cloud-init detects the
architecture at runtime, so nothing else changes.

```hcl
# infra/oci/terraform.tfvars
instance_shape = "VM.Standard.E5.Flex"   # default: "VM.Standard.A1.Flex"
ocpus          = 2                        # project cap: 2 (any shape)
memory_gb      = 12                       # project cap: 12 (any shape)
```

- **E5 is not Always Free.** It consumes Free Trial credits, roughly US$2/day for 2 OCPU / 12 GB
  at list price; check the OCI cost estimator. The network, bucket, IAM and the 50 GB boot
  volume are unchanged.
- **E5 is temporary.** Before the trial credits expire (**2027-01-17**), migrate back to A1 or
  decommission the VM. Non-Always-Free resources can be stopped or reclaimed when the trial ends.
- **Switching shape on an existing VM means replacing it.** ARM64 and AMD64 need different boot
  images and the image is in `ignore_changes`, so an in-place shape change will not work.
  Migrate like this:
  1. `ssh deploy@<ip> /opt/docchat/scripts/backup.sh` (off-site dump to Object Storage)
  2. Set `instance_shape` back to `VM.Standard.A1.Flex` and run
     `terraform -chdir=infra/oci apply -replace=oci_core_instance.app`. This is a new VM with a
     new public IP; DuckDNS updates itself within 5 minutes.
  3. Update the `DEPLOY_HOST` and `DEPLOY_KNOWN_HOSTS` secrets, copy `/opt/docchat/.env` across,
     and run the CD workflow.
  4. `ssh deploy@<new-ip> '/opt/docchat/scripts/restore.sh --from-oci latest --into-live --yes'`
     (export the values from `/etc/docchat/backup.env` and add `~/.local/bin` to `PATH` first,
     as in §9).

  The dynamic group (backup permissions) follows the new instance automatically, because its
  matching rule references `oci_core_instance.app.id`.

## 5. GitHub secrets and variables (5 min)
Repository → **Settings → Secrets and variables → Actions**:

| Kind | Name | Value |
|---|---|---|
| Secret | `DEPLOY_HOST` | `public_ip` output |
| Secret | `DEPLOY_SSH_KEY` | contents of `~/.ssh/docchat_deploy` (the **private** key) |
| Secret | `DEPLOY_KNOWN_HOSTS` | output of `ssh-keyscan <public_ip>`, run **after** you verified the host by logging in once |
| Secret | `DEPLOY_USER` | optional, defaults to `deploy` |
| Variable | `DEPLOY_DOMAIN` | `docchat-yourname.duckdns.org` |

Or from the CLI:
```bash
gh secret set DEPLOY_HOST --body "<public_ip>"
gh secret set DEPLOY_SSH_KEY < ~/.ssh/docchat_deploy
ssh-keyscan <public_ip> | gh secret set DEPLOY_KNOWN_HOSTS
gh variable set DEPLOY_DOMAIN --body "docchat-yourname.duckdns.org"
```
Optional: Settings → Environments → `production`, then add yourself as a required reviewer to
gate deploys. Settings → Branches, then require the CI checks on `main`.

> The GHCR image `ghcr.io/samiselim/docchat-production` is **public** (checked with an
> anonymous pull), so the server needs no registry credentials. If you make it private,
> add a `GHCR_PULL_TOKEN` secret (a PAT with `read:packages`).

## 6. Production `.env` on the server (3 min)
```bash
cp .env.production.example /tmp/docchat.env && $EDITOR /tmp/docchat.env   # fill every value
scp /tmp/docchat.env deploy@<public_ip>:/opt/docchat/.env
ssh deploy@<public_ip> 'chmod 600 /opt/docchat/.env' && rm /tmp/docchat.env
```
Setting `GRAFANA_ADMIN_PASSWORD` turns on the monitoring stack at `grafana.<domain>` and
`status.<domain>`. DuckDNS resolves subdomains automatically.

## 7. First deploy (2 min)
**Actions → CD → Run workflow** (or push any commit to `main`). The deploy job now runs: it
syncs the compose files and scripts, runs migrations, passes the readiness gate, then checks
`https://<domain>/readyz` through Traefik. Let's Encrypt issues the certificate on the first request.

## 8. Uptime Kuma (5 min)
Open `https://status.<domain>` and create the admin account. Then add:
1. **HTTP(s) – Keyword** monitor for `https://<domain>/readyz` with keyword `"status":"ok"`
   and a 60s interval.
2. **Push** monitor named "nightly backup" with a 25h heartbeat interval. Copy its push URL
   into the backup config on the VM:
   ```bash
   ssh ubuntu@<ip> 'echo "BACKUP_HEARTBEAT_URL=<push-url>" | sudo tee -a /etc/docchat/backup.env'
   ```
3. A notification channel (Telegram, email, ntfy…) on both monitors.

## 9. Verify backups (2 min)
```bash
ssh ubuntu@<ip> 'sudo systemctl start docchat-backup.service && journalctl -u docchat-backup -n 20'
# Rehearsal into a scratch DB. A non-interactive SSH session lacks the pipx PATH (oci CLI) and
# the OCI_* bucket settings that the systemd unit provides, so load both first.
ssh deploy@<ip> 'set -a; . /etc/docchat/backup.env; set +a; export PATH="$HOME/.local/bin:$PATH";
  /opt/docchat/scripts/restore.sh --from-oci latest'
```
Never add `--into-live --yes` to a rehearsal. A guarded version of this rehearsal, with the
evidence to keep, is in [OCI_PRODUCTION_DEPLOYMENT.md §11](OCI_PRODUCTION_DEPLOYMENT.md#11-restore-rehearsal).

## 10. Optional hardening
- Remote Terraform state: create a bucket and use the OCI S3-compatible endpoint as an `s3`
  backend (needs a Customer Secret Key). Until then, keep `infra/oci/terraform.tfstate` safe:
  it contains the DuckDNS token.
- Restrict `ssh_allowed_cidr` if you move deploys to a self-hosted runner.
- Rotate secrets on a schedule: see [RUNBOOK.md](RUNBOOK.md#rotate-secrets).

## 11. Optional: Guest Mode (public demo access)
Lets visitors try the app without credentials, with isolated temporary data and strict quotas.
It is off by default. Deploy the release with it off, then set `GUEST_MODE_ENABLED=true` in
`/opt/docchat/.env` and **recreate** the app container. See
[GUEST_MODE.md](GUEST_MODE.md) and the step-by-step
[GUEST_MODE_DEPLOYMENT_RUNBOOK.md](GUEST_MODE_DEPLOYMENT_RUNBOOK.md).

## Tear down
```bash
make destroy     # asks for confirmation; deletes the VM, network and backup bucket
```
