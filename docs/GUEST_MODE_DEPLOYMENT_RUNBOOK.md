# Guest Mode: production release and deployment runbook

Step-by-step release of Guest Mode to the existing OCI deployment. Every command is for **you to
run by hand**. Commands marked **(read-only)** change nothing.

Design reference: [GUEST_MODE.md](GUEST_MODE.md) · Merging the branches:
[GUEST_MODE_MERGE_RUNBOOK.md](GUEST_MODE_MERGE_RUNBOOK.md) · General ops: [RUNBOOK.md](RUNBOOK.md)

Conventions used below:

```bash
# On your workstation
DOMAIN=<your-subdomain>.duckdns.org
HOST=<vm public ip>                       # the DEPLOY_HOST secret value
ssh deploy@$HOST                          # everything marked [VM] runs here, in /opt/docchat

# [VM] once per shell
cd /opt/docchat
export IMAGE_TAG="$(cat .deploy/current_tag)"
DC="docker compose -f docker-compose.prod.yml"
grep -qE '^GRAFANA_ADMIN_PASSWORD=.+' .env && DC="$DC -f docker-compose.monitoring.yml"
# psql helper (variables are expanded inside the db container)
dbq() { $DC exec -T db sh -c "psql -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -tA -c \"$1\""; }
```

`DC` mirrors exactly how `scripts/deploy.sh` builds its compose command. That matters: if you
recreate the app **without** the monitoring overlay, it leaves the `monitoring` network and
Prometheus can no longer scrape it.

---

## A. Release summary

| Item | Detail |
|---|---|
| Current production | One OCI VM (`/opt/docchat`): Traefik + app (single uvicorn worker) + Postgres/pgvector, optional Prometheus/Grafana/Uptime Kuma overlay. CD: GitHub Actions → GHCR → SSH → `scripts/deploy.sh`. |
| New functionality | Optional Guest Mode: anonymous temporary sessions, isolated data, quotas, cleanup, built-in demo PDF, guest UI, guest metrics and dashboard row |
| Affected components | App image (code, templates, bundled demo PDF), database schema (migration `0003`), Grafana dashboard JSON, Prometheus alert rules |
| Unaffected | Dockerfile, compose files, deploy/backup/restore scripts, CI/CD workflows, Terraform/OCI, Traefik config, volumes, ports |
| Required changes | **None to deploy.** Guest Mode stays off until you add `GUEST_MODE_ENABLED=true` to `/opt/docchat/.env`. |
| Expected impact (guest mode off) | Admin experience unchanged, except: `/api/documents` and the admin UI list only admin-owned documents (all existing documents are admin-owned); a new CSRF check refuses cross-origin POST/DELETE; the system prompt now treats sources as untrusted and answers in the question's language. |
| Expected downtime | The same as any deploy: a few seconds while the single app container is recreated. Migration `0003` is metadata-only plus a small index rebuild on `documents` (sub-second at current sizes). Enabling Guest Mode later costs another few seconds of recreation. |
| Prerequisites | Healthy production, a recent backup, deploy secrets present (CD deploy job not skipped), your local `main` synchronized (see the merge runbook) |

Code-evidence answers to the release questions:

| Question | Answer | Evidence |
|---|---|---|
| Deploy directly via existing CD? | Yes | No workflow, compose, script or infra change; CD deploys every push to `main` |
| Existing deployments keep working with guest mode off? | Yes | `GUEST_MODE_ENABLED` defaults to `false`; suite passes with the flag off and on; upgrade drill |
| New required env vars | None | Every `GUEST_*` setting has a default |
| Optional env vars | `GUEST_MODE_ENABLED` and the 12 `GUEST_*` limits | `app/config.py` |
| Must `/opt/docchat/.env` change before deploying? | No | Defaults apply. Pre-adding the block with `false` is recommended (step C) and harmless: the previous release ignores unknown variables (`extra="ignore"`). |
| Compose passes new vars into the container? | Yes | `docker-compose.prod.yml` → `app.env_file: .env` passes every variable |
| Deploy runs migrations automatically? | Yes | `deploy.sh`: `alembic upgrade head` before switching the app (after a pre-deploy `pg_dump`) |
| Migrations compatible with the deployed version? | Yes | Additive. The previous image runs on revision `0003` (`/readyz` `state: ahead`), verified by `scripts/test-upgrade-compat.sh` with real containers. |
| Admin documents survive? | Yes | `owner_type` defaults to `admin`; tested in `tests/test_migrations.py` and the drill (chat history is not stored server-side) |
| Extra persistent volumes? | No | Demo PDF ships in the image; data lives in the existing Postgres volume |
| Background worker or scheduler? | No | Cleanup is an asyncio task inside the app process; advisory locks make it safe if you ever add workers |
| Additional services? | No | — |
| Demo needs an init command? | No | Automatic at startup when guest mode is on; optional `python -m app.demo` |
| Demo init consumes API credits? | No | Local fastembed embeddings only; tested with the LLM patched to fail |
| Readiness endpoint still works? | Yes | Unchanged; expects revision `0003` after migration |
| Automatic rollback works after migration? | Yes | Previous image stays ready on the new schema (drill) |
| Rollback requires migration reversal? | No | — |
| Enable/disable without rebuilding? | Yes | `.env` change plus container **recreation** (not `restart`) |
| OCI or infrastructure changes? | No | — |

## B. Pre-deployment checklist (all read-only)

```bash
# Workstation
curl -fsS https://$DOMAIN/readyz | jq                       # expect status ok, state current, version = deployed SHA
gh run list --workflow cd.yml --limit 3                     # last deploy succeeded; deploy job NOT skipped
gh secret list && gh variable list                          # DEPLOY_HOST, DEPLOY_SSH_KEY, DEPLOY_KNOWN_HOSTS, (DEPLOY_USER) + DEPLOY_DOMAIN

# [VM]
scripts/deploy.sh --status                                  # current tag (= deployed commit SHA), previous tag
$DC ps --format 'table {{.Service}}\t{{.Status}}\t{{.Image}}'   # all Up; app/db (healthy)
dbq "SELECT version_num FROM alembic_version"               # expect 0002
dbq "SELECT count(*) FROM information_schema.columns WHERE table_name='documents' AND column_name='owner_type'"   # expect 0 (not migrated yet)
dbq "SELECT count(*) FROM documents"; dbq "SELECT count(*) FROM chunks"    # note both numbers
df -h / ; free -h                                           # > 5 GB free disk, > 1 GB free memory
cut -d= -f1 .env | sort                                     # variable NAMES only (no values)
grep -c '^GUEST_' .env || true                              # 0 before step C
ls -lt backups/pre-deploy | head -3                         # deploy.sh will add one more
sudo systemctl list-timers --all | grep docchat-backup      # run as the ubuntu user (needs sudo)
```

Backup verification. This lists the remote objects (read-only). The bucket settings and the pipx
`PATH` are needed in an SSH shell:

```bash
# [VM]
set -a; . /etc/docchat/backup.env; set +a; export PATH="$HOME/.local/bin:$PATH"
oci os object list --namespace "$OCI_NAMESPACE" --bucket-name "$OCI_BUCKET" --prefix postgres/ \
  --fields name,size,timeCreated --query 'data[-3:].{name:name,size:size,created:"time-created"}' --output table
```

Expect a dump from the last 24 hours. Optional restore drill (writes only a scratch database,
then drops it): `scripts/restore.sh --from-oci latest`, which prints `RESTORE_RESULT
documents=… chunks=…`.

## C. Configuration changes

| Variable | Default | Recommended production | Required | Purpose | Container recreation |
|---|---|---|---|---|---|
| `GUEST_MODE_ENABLED` | `false` | `false` in phase 1, `true` in phase 2 | No | Master switch | Yes |
| `GUEST_SESSION_TTL_MINUTES` | `30` | `30` | No | Session lifetime | Yes |
| `GUEST_MAX_DOCUMENTS` | `2` | `2` | No | Uploads per session | Yes |
| `GUEST_MAX_UPLOAD_MB` | `5` | `5` (≤ `MAX_UPLOAD_MB`) | No | Guest file size | Yes |
| `GUEST_MAX_PAGES` | `20` | `20` (≤ `MAX_PAGES`) | No | Guest page cap | Yes |
| `GUEST_MAX_CHUNKS` | `120` | `120` | No | Guest text-size cap | Yes |
| `GUEST_MAX_QUESTIONS` | `10` | `10` | No | Questions per session | Yes |
| `GUEST_MAX_OUTPUT_TOKENS` | `512` | `512` | No | Guest answer length | Yes |
| `GUEST_MAX_SESSIONS_PER_IP_PER_DAY` | `10` | `10` (leaves room for visitors behind a shared corporate NAT; lower it if abused) | No | Abuse control | Yes |
| `GUEST_GLOBAL_DAILY_QUESTIONS` | `100` | Below your Gemini daily request quota minus admin usage | No | Protects the LLM quota | Yes |
| `GUEST_MAX_CONCURRENT_PROCESSING` | `2` | `2` | No | CPU protection while embedding | Yes |
| `GUEST_CLEANUP_INTERVAL_MINUTES` | `15` | `15` | No | Cleanup cadence | Yes |
| `GUEST_DEMO_ENABLED` | `true` | `true` | No | Sample document | Yes |

Guest mode requires `ADMIN_PASSWORD` (already mandatory in production) and uses
`SESSION_SECRET` (already set) to hash client IPs.

Recommended block. Add it **before merging** with the flag off; nothing changes until phase 2:

```bash
# [VM] back up, then append only if no GUEST_ lines exist yet (never overwrites other credentials)
cd /opt/docchat
cp -p .env ".env.bak.$(date -u +%Y%m%dT%H%M%SZ)"           # keeps mode 600; delete after the release
if grep -q '^GUEST_' .env; then echo "GUEST_* already present - edit those lines instead"; else
cat >> .env <<'EOF'

# ---- Guest Mode (see docs/GUEST_MODE.md)
GUEST_MODE_ENABLED=false
GUEST_SESSION_TTL_MINUTES=30
GUEST_MAX_DOCUMENTS=2
GUEST_MAX_UPLOAD_MB=5
GUEST_MAX_QUESTIONS=10
GUEST_MAX_SESSIONS_PER_IP_PER_DAY=10
GUEST_GLOBAL_DAILY_QUESTIONS=100
GUEST_MAX_CONCURRENT_PROCESSING=2
GUEST_CLEANUP_INTERVAL_MINUTES=15
GUEST_DEMO_ENABLED=true
EOF
fi
chmod 600 .env && ls -l .env && grep '^GUEST_' .env           # GUEST_ lines only: they hold no secrets
```

The previous release ignores these variables, so adding them before the merge is safe.

## D. Database migration plan

| Item | Value |
|---|---|
| File | `migrations/versions/0003_guest_sessions.py` |
| Revision | `0003`, `down_revision = "0002"` (linear; no other new revisions) |
| Changes | New tables `guest_sessions`, `guest_quota_counters`. `documents.owner_type` (NOT NULL DEFAULT `'admin'`) and `documents.guest_session_id` (FK, ON DELETE CASCADE). Check `ck_documents_owner`. Indexes `ix_guest_sessions_expires_at`, `ix_documents_owner_type`, `ix_documents_guest_session_id`. Unique `ix_documents_sha256` replaced by unique `ux_documents_owner_sha256 (owner_type, guest_session_id, sha256) NULLS NOT DISTINCT`. |
| Existing data | Every existing document becomes `owner_type='admin'` (private). Chunks and embeddings are untouched. |
| Execution | **Automatic**: `deploy.sh` runs `alembic upgrade head` in a one-off container after the pre-deploy `pg_dump`. Do not run it manually as well. |
| Transactionality | The whole upgrade runs in one transaction; on error nothing changes and the app stays on the old image (CD job fails) |
| Backward compatibility | The previous image runs on `0003` (verified) |

Post-migration verification:

```bash
# [VM] (read-only)
dbq "SELECT version_num FROM alembic_version"                                  # 0003
dbq "SELECT owner_type, count(*) FROM documents GROUP BY 1"                    # admin = previous total
dbq "SELECT count(*) FROM chunks"                                              # unchanged
dbq "SELECT indexname FROM pg_indexes WHERE tablename='documents' ORDER BY 1"  # includes ux_documents_owner_sha256
```

If the migration fails: the CD run is red and the app keeps serving the old version. Read the job
log and `docker logs` of the one-off container, fix forward, and push. No data was changed.

## E. Deployment trigger

- **Merging the final PR into `main` automatically starts a production deployment**:
  `cd.yml` runs on every push to `main`, the deploy job runs because the secrets exist, and
  `deploy.sh` migrates and switches the image.
- Do these **before merging**: section B (health, backup), section C (pre-add the block with
  `false`), and the go/no-go list (section J).
- **Avoid duplicate deployments**: merge once. Don't push other commits to `main` while it
  deploys (`concurrency: cd-main` queues them anyway). Don't run `workflow_dispatch` after a
  merge that already deployed.
- Use `workflow_dispatch` **only** to retry: `gh workflow run cd.yml --ref main`, then
  `gh run watch`. Use it when the automatic run failed for a transient reason or deployment did
  not happen. Confirm the **Deploy to OCI VM** job actually ran and was not skipped.

## F. Two-phase rollout

### Phase 1: new version, guest mode OFF

1. Merge the PR (see the merge runbook). Watch it: `gh run watch` on the new CD run.
2. Verify with section G, items 1–8 and 17–20. Everything should look exactly as before, with
   the schema at `0003`.
3. Leave it running for at least one cleanup interval (15 min). Check the logs for errors:
   `$DC logs --since 20m app | grep -c '"level": "error"'` should print `0`.

### Phase 2: enable guest mode (no rebuild)

```bash
# [VM]
cd /opt/docchat && export IMAGE_TAG="$(cat .deploy/current_tag)"
sed -i 's/^GUEST_MODE_ENABLED=.*/GUEST_MODE_ENABLED=true/' .env && grep '^GUEST_MODE_ENABLED' .env
# Recreate (NOT restart): `docker compose restart` keeps the old environment.
# Re-running deploy.sh with the SAME tag gives you its readiness gate; migrations are a no-op.
scripts/deploy.sh "$IMAGE_TAG"
```

Alternative without the gate: `$DC up -d --no-deps --wait app`. Expect a few seconds of
unavailability while the container is replaced. The first startup also indexes the demo PDF
(local CPU, a few seconds).

Reload Prometheus so the two new alert rules load. CD synced the file, but an unchanged
Prometheus container is not restarted:

```bash
# [VM]
$DC exec prometheus wget -qO- --post-data='' http://127.0.0.1:9090/-/reload && echo reloaded
```

Grafana picks up the dashboard change automatically (file provisioning).

## G. Post-deployment verification

| # | Check | Command / steps | Expected |
|---|---|---|---|
| 1 | Containers | `$DC ps` | all `Up`; app and db `(healthy)` |
| 2 | Readiness | `curl -fsS https://$DOMAIN/readyz \| jq` | `status: ok`, `migration.state: current`, `expected: 0003` |
| 3 | Deployed version | same JSON `version`; `scripts/deploy.sh --status` | the merge commit SHA |
| 4 | HTTPS / redirect | `curl -sI http://$DOMAIN/login \| grep -iE '^(HTTP\|location)'`; `curl -s -o /dev/null -w '%{http_code}\n' https://$DOMAIN/login` | `308` (Traefik v3 permanent redirect) to `https://$DOMAIN/login`; `200` (use GET: `curl -I` sends HEAD, which the route answers with `405`) |
| 5 | Schema | section D queries | `0003`; admin count = before |
| 6 | Admin login | browser: `/login` → Sign In | admin workspace, **no** Guest Mode bar |
| 7 | Admin documents | admin UI / `curl -H "Authorization: Bearer <ADMIN_PASSWORD>" https://$DOMAIN/api/documents` | same documents as before |
| 8 | RAG (admin) | ask a question about an existing document | cited answer from your document |
| 9 | Guest login *(phase 2)* | private window → `/login` → **Continue as Guest** | Guest Mode bar: 10 of 10 questions, 2 of 2 uploads, about 30 minutes |
| 10 | Demo | **Try Sample Document**, then a suggestion chip | "Introduction to Kubernetes and DevOps.pdf · read-only"; cited answer; 9 of 10 |
| 11 | PDF upload | upload a small non-sensitive PDF | "Indexed …"; 1 of 2 uploads |
| 12 | Processing and RAG | ask about the uploaded PDF | cited answer from it |
| 13 | Isolation | in a 2nd private window start another guest; in the admin window check the list | neither guest sees the other's file; admin list unchanged |
| 14 | Quotas | in a guest window ask until the limit | toast: "You have used all 10 questions…" (HTTP 429) |
| 15 | Expiry | optional: `dbq "UPDATE guest_sessions SET expires_at = now() WHERE ended_at IS NULL"` (ends all guest sessions), then reload | redirected to `/login?expired=1` |
| 16 | Cleanup | **End Session** in a guest window; `dbq "SELECT count(*) FROM documents WHERE owner_type='guest'"` | that guest's documents gone at once; expired ones within 15 min |
| 17 | Metrics | `$DC exec -T app python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8000/metrics').read().decode())" \| grep -E '^guest_sessions_(created_total\|active)'` | metrics present |
| 18 | Grafana | `https://grafana.$DOMAIN` → docchat dashboard | new **Guest usage** row with data after phase 2 |
| 19 | Uptime Kuma | `https://status.$DOMAIN` | readiness monitor green (keyword `"status":"ok"` still matches) |
| 20 | Backups | `sudo systemctl list-timers \| grep docchat-backup` (as `ubuntu`) | next run scheduled; next morning a new object in the bucket |
| 21 | Forwarded-IP trust *(phase 2)* | Workstation: `curl -s -o /dev/null -w '%{http_code}\n' -X POST -H "X-Forwarded-For: 203.0.113.7" https://$DOMAIN/guest/start`. [VM] (your public IP is the first field of `$SSH_CLIENT`): `$DC exec -T app python -c "from app.guest import hash_ip as h; print('real', h('$(echo $SSH_CLIENT \| cut -d' ' -f1)')); print('spoofed', h('203.0.113.7'))"`, then `dbq "SELECT scope, value FROM guest_quota_counters WHERE day = CURRENT_DATE AND counter = 'sessions'"` | `303`; the counter row is `ip:<real hash>`, and no row has the spoofed hash: the app keys guests by your real IP, not by a client-supplied header (nor by a Docker gateway address). Uses one of your IP's daily guest sessions. |
| 22 | CSRF | `curl -s -o /dev/null -w '%{http_code}\n' -X POST -H "Origin: https://evil.example" https://$DOMAIN/guest/start` | `403` |

## H. Rollback runbook

Four different tools. Use the lightest one that fixes the problem:

| Kind | What changes | When |
|---|---|---|
| Feature-flag rollback | `.env` only | Guest Mode misbehaves, app healthy |
| Application rollback | app image only (schema stays `0003`) | new version unhealthy |
| Migration reversal | schema `0003` → `0002` (deletes guest and demo rows) | last resort, schema itself is the problem |
| Database restoration | entire database from a dump | data damaged |

### Scenario 1: Guest Mode problem, application healthy

```bash
# [VM]
cd /opt/docchat && export IMAGE_TAG="$(cat .deploy/current_tag)"
sed -i 's/^GUEST_MODE_ENABLED=.*/GUEST_MODE_ENABLED=false/' .env
$DC up -d --no-deps --wait app                         # recreate; guest routes now 404, guest cookies refused
# optional: end all guest sessions now and purge their data immediately
dbq "UPDATE guest_sessions SET ended_at = now() WHERE ended_at IS NULL"
$DC exec -T app python -c "from app.cleanup import cleanup_expired; print(cleanup_expired())"
curl -fsS https://$DOMAIN/readyz | jq .status          # "ok"
```

There's no image change and no migration. The admin is unaffected.

### Scenario 2: new application version unhealthy

- **During the deploy**: nothing to do. `deploy.sh` already restored the previous image when the
  readiness gate failed, and the CD job is red.
- **After a successful deploy**:

  ```bash
  # [VM] 1) stop guest traffic first (the old release would show guest/demo docs to the admin)
  sed -i 's/^GUEST_MODE_ENABLED=.*/GUEST_MODE_ENABLED=false/' .env
  # 2) switch back to the previous image; --rollback skips migrations by design
  scripts/deploy.sh --rollback
  curl -fsS https://$DOMAIN/readyz | jq '{status, version, migration}'   # ok, previous SHA, state "ahead"
  # 3) optional cleanup of non-admin rows the old release cannot tell apart (admin data untouched)
  dbq "SELECT owner_type, count(*) FROM documents GROUP BY 1"
  dbq "DELETE FROM documents WHERE owner_type <> 'admin'"     # demo is re-created automatically later
  ```

- **Code on `main`**: don't `git revert` the whole merge. The reverted code no longer contains
  migration `0003`, so the next CD deploy fails at `alembic upgrade head` ("Can't locate revision
  0003"). Prefer to **fix forward**. If you must revert, keep
  `migrations/versions/0003_guest_sessions.py` in the tree (revert the other files only).

### Scenario 3: migration incompatibility or data issue

1. **Contain**: Scenario 1 (flag off). If admin features misbehave, Scenario 2 (previous image,
   which works on the new schema).
2. **Assess (read-only)**:
   `dbq "SELECT owner_type, count(*) FROM documents GROUP BY 1"`,
   `dbq "SELECT count(*) FROM chunks"`. Compare with the numbers from section B.
3. **Find the right snapshot and inspect it without touching live data**. `deploy.sh` takes a
   snapshot before *every* deploy, so Phase 2 (and any rollback) added snapshots that are already
   at schema `0003`. You want the one taken by the **first** deploy of the new SHA:

   ```bash
   # [VM] (read-only, apart from the scratch DB that restore.sh creates and drops)
   grep -E "deployed|rollback" .deploy/history.log | tail -5    # time of the first "deployed <new sha>"
   ls -lt backups/pre-deploy/                                   # snapshot names are UTC timestamps
   scripts/restore.sh backups/pre-deploy/<timestamp just before that deploy>.dump
   # expect: RESTORE_RESULT documents=<pre-release count> chunks=<…> schema=0002
   ```
4. **Only if admin data is really damaged**: restore that snapshot into live. Roll the app
   back **first**: the previous image works on both schemas, but the new image does not work on
   `0002`.

   ```bash
   # [VM] the snapshot was taken by deploy.sh right before migration 0003 (schema 0002)
   SNAP=backups/pre-deploy/<the file verified in step 3: schema=0002>
   scripts/deploy.sh --rollback                            # previous image (skips migrations)
   scripts/restore.sh "$SNAP" --into-live --yes            # stops app, restores 0002 data, starts app
   curl -fsS https://$DOMAIN/readyz | jq '{status, migration}'   # ok, state current (0002)
   ```

   Data written after that snapshot is lost. Check the nightly OCI dump timestamp first, in case a
   newer backup is better.
5. **Migration reversal** (last resort; prefer step 4). It must use the **new** image, because
   the old image doesn't contain revision `0003`:

   ```bash
   # [VM] roll the app back first, then downgrade with the NEW image (it holds revision 0003).
   # Deletes guest and demo documents; keeps admin documents.
   NEW_SHA="$(cat .deploy/current_tag)"
   scripts/deploy.sh --rollback
   IMAGE_TAG="$NEW_SHA" $DC run --rm --no-deps app alembic downgrade 0002
   curl -fsS https://$DOMAIN/readyz | jq '{status, migration}'   # ok, state current (0002)
   ```

## I. Troubleshooting

| Symptom | Likely cause | Diagnostic | Resolution | Rollback? |
|---|---|---|---|---|
| App won't start after phase 2; logs show a `ValidationError` | Invalid `GUEST_*` value (e.g. `GUEST_MAX_UPLOAD_MB` > `MAX_UPLOAD_MB`, or no `ADMIN_PASSWORD`) | `$DC logs --tail 50 app` | Fix `.env`, then `$DC up -d --no-deps --wait app` | No |
| "Continue as Guest" missing | Flag not loaded (container restarted, not recreated) | `$DC exec -T app env \| grep GUEST_MODE` | `$DC up -d --no-deps app` | No |
| Every visitor gets "limit of guest sessions from your network" | Shared NAT, or the proxy IP seen as the client | `dbq "SELECT scope, value FROM guest_quota_counters WHERE day = CURRENT_DATE"` (one `ip:` row carrying everyone) | Raise `GUEST_MAX_SESSIONS_PER_IP_PER_DAY`; check uvicorn proxy headers/Traefik | No |
| "Guest capacity for today has been reached" | Global budget used | same query, `scope='global'` | Raise `GUEST_GLOBAL_DAILY_QUESTIONS` within the LLM quota, or wait for the UTC day | No |
| Answers say the AI provider is rate-limiting | Gemini quota | Grafana LLM errors / `guest_llm_errors_total` | Lower guest limits; quotas are refunded on these errors | No |
| "Guest document processing is busy" | Concurrent slot limit | `guest_quota_rejections_total{limit="processing"}` | Retry; raise `GUEST_MAX_CONCURRENT_PROCESSING` carefully (CPU) | No |
| Sample document missing | Demo init failed at startup | `$DC logs app \| grep -i demo` | `$DC exec -T app python -m app.demo` | No |
| Expired guest data not shrinking | Cleanup failing | `$DC logs app \| grep -i "guest cleanup"`; `GuestCleanupFailing` alert | Fix the DB error; run `cleanup_expired()` manually (Scenario 1 command) | No |
| Admin sees "Cross-site request refused" (403) | Request carried another `Origin` (e.g. an unusual proxy or host name) | Browser devtools, request headers | Access via the canonical `https://$DOMAIN` | No |
| `/readyz` 503 with `state: behind` | Migration didn't run | `dbq "SELECT version_num FROM alembic_version"` | Re-run `scripts/deploy.sh <sha>` | No |
| New version 5xx, readiness failing | Release defect | `$DC logs --tail 100 app` | — | Yes (Scenario 2) |
| Admin data counts differ after migration | Data issue | section D queries | — | Yes (Scenario 3) |

## J. Final go / no-go checklist

Before merging:
- [ ] All branches reviewed; final PR CI green (lint, tests, Docker + Trivy, Terraform, gitleaks, backup drill)
- [ ] `scripts/test-upgrade-compat.sh <previous image> <release candidate>` passed locally
- [ ] Production healthy (`/readyz` ok, `state: current`, revision `0002`); last CD deploy not skipped
- [ ] Nightly backup from the last 24 h present in OCI; restore rehearsal OK (optional)
- [ ] Recorded: current tag, document and chunk counts, free disk/memory
- [ ] `.env` backed up; guest block pre-added with `GUEST_MODE_ENABLED=false`
- [ ] Rollback commands for Scenarios 1–3 at hand; you know not to revert the migration file
- [ ] `GUEST_GLOBAL_DAILY_QUESTIONS` checked against the Gemini daily quota
- [ ] Privacy text acceptable for public visitors

Phase 1 → Phase 2:
- [ ] Section G 1–8 and 17–20 pass; no error logs for 15 min

After Phase 2:
- [ ] Section G 9–16, 21, 22 pass; Prometheus reloaded; Grafana Guest usage row shows data
- [ ] `.env.bak.*` removed from `/opt/docchat` once stable (they contain secrets)
