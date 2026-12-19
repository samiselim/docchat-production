# docchat runbook

Production layout on the VM:

```
/opt/docchat/
├── .env                          secrets (600, deploy user)
├── docker-compose.prod.yml       synced from git by CD on every deploy
├── docker-compose.monitoring.yml
├── monitoring/                   Prometheus + Grafana config
├── scripts/                      deploy.sh, backup.sh, restore.sh
├── .deploy/                      current_tag, previous_tag, history.log
└── backups/
    ├── nightly/                  backup.sh output (also uploaded to OCI)
    └── pre-deploy/               snapshot before every deploy (last 5)
```

The first production deployment, including issues hit and open items, is recorded in
[OCI_PRODUCTION_DEPLOYMENT.md](OCI_PRODUCTION_DEPLOYMENT.md).

Shortcut used below: `ssh deploy@$HOST` and `cd /opt/docchat`. Compose commands need the
deployed tag: `export IMAGE_TAG=$(cat .deploy/current_tag)`.

---

## Deploy

**Normal path:** merge to `main`. CD runs the CI gates, builds `ghcr.io/samiselim/docchat-production:<sha>`
for amd64 and arm64, then runs `scripts/deploy.sh <sha>` over SSH:

1. pull the image
2. `pg_dump` snapshot to `backups/pre-deploy/`
3. `alembic upgrade head` (one transaction: a failed migration changes nothing)
4. recreate the `app` container
5. readiness gate: `/readyz` must return 200 within 90 s (DB reachable, schema not behind)
6. on failure, automatic rollback to the last good tag, and the job goes red

CD then checks `https://<domain>/readyz` from the internet and confirms the reported
`version` equals the SHA. If that fails, it runs `deploy.sh --rollback`.

**Manual deploy of a specific tag** (any SHA that CD built):
```bash
ssh deploy@$HOST /opt/docchat/scripts/deploy.sh <git-sha>
```

**Status:** `ssh deploy@$HOST /opt/docchat/scripts/deploy.sh --status`

**Rules for migrations (expand/contract).** Rollback switches the image but never downgrades the
schema, so every migration must keep the *previous* release working:
- Add columns as nullable or with defaults. Backfill in a later release.
- Drop or rename only in a release *after* no running code uses the old shape.
- `/readyz` reports `migration.state = ahead` after a rollback. This is expected and healthy.

## Rollback

| Situation | Action |
|---|---|
| Deploy failed the readiness gate | Nothing. `deploy.sh` already rolled back. Read the job log. |
| Bad release is live and healthy but wrong | `ssh deploy@$HOST /opt/docchat/scripts/deploy.sh --rollback` |
| Need an older release | `ssh deploy@$HOST /opt/docchat/scripts/deploy.sh <older-sha>` |
| A migration corrupted data | Restore the newest `backups/pre-deploy/*.dump` (see below), then deploy the previous SHA |

Then revert the commit on `main` so the next CD run doesn't redeploy it.

## Restore

`restore.sh` targets a **scratch database** by default, so rehearsals are always safe.

For `--from-oci` over SSH, first load the bucket settings and the pipx `PATH`; the systemd backup
unit sets these but an interactive shell does not
([background](OCI_PRODUCTION_DEPLOYMENT.md#11-restore-rehearsal)):
```bash
set -a; . /etc/docchat/backup.env; set +a; export PATH="$HOME/.local/bin:$PATH"
```

```bash
cd /opt/docchat
scripts/restore.sh --latest                                  # newest local dump -> scratch DB, verify
scripts/restore.sh --from-oci latest                         # newest object in the bucket
scripts/restore.sh backups/pre-deploy/<ts>.dump              # specific file
```

To **replace the live database** (stops the app, restores, verifies, restarts):
```bash
set -a; . /etc/docchat/backup.env; set +a          # OCI bucket settings, for --from-oci
export PATH="$HOME/.local/bin:$PATH"               # oci CLI (pipx) for the deploy user
scripts/restore.sh --from-oci latest --into-live --yes
```

Verification prints `documents=… chunks=… schema=…`. It fails if the dump has no
`alembic_version` or if chunks lost their embeddings. Locally, `make backup-test` runs the whole
seed → backup → restore → compare drill (CI runs it on every PR).

If the VM is lost entirely: `make oci-apply` (new VM), redo SETUP_STEPS 5–7, then restore from
OCI with `--into-live`.

## Rotate secrets

Rotate every 90 days, and immediately if one leaks.

| Secret | Where | Rotation |
|---|---|---|
| `ADMIN_PASSWORD` | `/opt/docchat/.env` | edit, then `docker compose -f docker-compose.prod.yml up -d app` (the readiness gate isn't needed) |
| `SESSION_SECRET` | `/opt/docchat/.env` | same as above. All sessions are invalidated and users log in again |
| `GEMINI_API_KEY` (or other LLM key) | AI Studio + `.env` | create the new key, update `.env`, recreate `app`, **then** delete the old key |
| `POSTGRES_PASSWORD` | DB + `.env` | `docker compose exec db psql -U docchat -c "ALTER USER docchat PASSWORD '<new>'"`, update `.env`, recreate `app` |
| `GRAFANA_ADMIN_PASSWORD` | Grafana UI (stored in its DB) + `.env` | change it in the Grafana UI, then update `.env` to match |
| CI deploy key | GitHub secret + `~deploy/.ssh/authorized_keys` | add the new public key, update `DEPLOY_SSH_KEY`, run CD, remove the old key |
| DuckDNS token | duckdns.org + `/etc/docchat/duckdns.env` | regenerate, edit the file, `systemctl start duckdns` |
| OCI API key (Terraform) | OCI console + `~/.oci` | add the new key, update `fingerprint`/`private_key_path`, delete the old one |

Backups use an **instance principal**, so there are no OCI keys on the server to rotate.

After any rotation: `curl -fsS https://<domain>/readyz` and log in once.

## Guest Mode

- **Disable immediately**: set `GUEST_MODE_ENABLED=false` in `/opt/docchat/.env`, then recreate
  the app with the same compose files `deploy.sh` uses (a `restart` does not reload `.env`).
  No rebuild and no migration are needed.
- **Purge guest data now**: `IMAGE_TAG=$(cat .deploy/current_tag) docker compose -f
  docker-compose.prod.yml exec -T app python -c "from app.cleanup import cleanup_expired;
  print(cleanup_expired())"`. This only removes ended
  or expired guest sessions; admin and demo data are never touched.
- **App rollback with guest data present**: the previous release shows guest and demo documents
  to the admin. Disable guest mode first.
- Full procedures: [GUEST_MODE_DEPLOYMENT_RUNBOOK.md](GUEST_MODE_DEPLOYMENT_RUNBOOK.md) ·
  design: [GUEST_MODE.md](GUEST_MODE.md).

## Triage cheatsheet

| Symptom | Look at |
|---|---|
| Site down | Uptime Kuma; `docker compose -f docker-compose.prod.yml ps`; `docker logs docchat-traefik-1` |
| Certificate errors | Traefik logs mention `acme`. Port 80 must be reachable (security list and host iptables). Check DuckDNS points at the VM: `dig +short <domain>` |
| `/readyz` 503 with `state: behind` | Migrations didn't run: `docker compose run --rm app alembic upgrade head` |
| Chat says "rate-limiting" | Gemini free-tier quota. Grafana → LLM errors. Wait, or switch `LLM_PROVIDER` |
| Slow answers | Grafana → LLM latency vs. retrieval latency. LLM latency is outside our control |
| Disk filling | `docker system df`; `du -sh backups/*`; Prometheus retention is capped at 2 GB |
| `oci: command not found` in an SSH session | Add `~/.local/bin` to `PATH` and load `/etc/docchat/backup.env` (see Restore) |
| Instance create fails with "Out of host capacity" | Run a capacity report per AD and consider the E5 fallback: [deployment record §4](OCI_PRODUCTION_DEPLOYMENT.md#4-terraform-and-the-a1-capacity-incident) |
| Upload fails or a page is reported as skipped | Expected failures are 4xx with the limit in the message (size 413; pages/text/no text/damaged 422; guest quota 429). Pages pypdf cannot parse (e.g. huge vector drawings) are skipped and named. A 500 is a bug: find it with `docker compose logs app \| grep '"status": 500'`, then the traceback by time. Reproduce with `scripts/test-prod-uploads.sh` (read-only prod stack; `DOCCHAT_REAL_PDF=/path` adds a real file) |
| Guest limits or capacity messages | `guest_quota_rejections_total{limit=…}` in Grafana "Guest usage"; see the Guest Mode runbook |
| Brute force on SSH | `sudo fail2ban-client status sshd` |
| Logs | `docker compose logs app \| jq 'select(.level=="error")'`. Every line has a `request_id`, which is also returned in the `X-Request-ID` header |
