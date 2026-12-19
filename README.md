# docchat-production

**Chat with your PDFs, with cited answers, run like a real production service for $0/month.**

![docchat demo: upload a PDF, ask a question, get an answer citing the page](docs/assets/demo.gif)

[![CD](https://github.com/samiselim/docchat-production/actions/workflows/cd.yml/badge.svg)](https://github.com/samiselim/docchat-production/actions/workflows/cd.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

The AI part is deliberately small and solid: a RAG pipeline that uploads a PDF, extracts the
text, chunks it, embeds it on the CPU, stores it in pgvector, and answers with
`[S1]`-style citations. **The DevOps is the point:**
multi-arch images, Terraform, hardened cloud-init, Traefik with Let's Encrypt, CI gates (tests,
Trivy, gitleaks, Terraform plan, backup drill), SSH deploys with a readiness gate and automatic
rollback, nightly off-site backups, and Prometheus/Grafana/Uptime Kuma.

| Layer | Stack |
|---|---|
| **App** | FastAPI · HTMX · SQLAlchemy/Alembic · Postgres 17 + pgvector (HNSW) · fastembed `bge-small-en-v1.5` (local, CPU) |
| **LLM** | Provider-agnostic over plain HTTPS: **Gemini** (free tier, default) · Anthropic · OpenAI · mock (no key) |
| **Ops** | `/healthz` · `/readyz` (migration-aware) · `/metrics` · JSON logs with request IDs · rate limiting · upload limits · admin auth · CSP |
| **Guest Mode** | Optional, off by default: anonymous 30-minute sessions with isolated data, atomic quotas, automatic cleanup and a built-in sample document ([docs/GUEST_MODE.md](docs/GUEST_MODE.md)) |
| **Infra** | Oracle Cloud Always Free A1 (ARM) · Terraform · cloud-init · Traefik v3 + Let's Encrypt · DuckDNS · GHCR |
| **Alt infra** | AWS ECS Fargate (ARM64) + ALB + RDS. Same image, plan-only in CI |

---

## Architecture

```mermaid
flowchart TB
    user([Browser / API client]) -->|HTTPS 443| traefik
    subgraph vm["OCI Always Free VM · A1.Flex ARM · 2 OCPU / 12 GB"]
        traefik["Traefik v3 · Let's Encrypt<br/>HTTP→HTTPS · HSTS · rate + body limits"]
        subgraph app["app container · non-root · read-only FS"]
            api["FastAPI + HTMX<br/>auth · rate limit · /metrics"]
            emb["fastembed bge-small<br/>ONNX on CPU"]
        end
        db[("Postgres 17<br/>pgvector HNSW")]
        subgraph mon["monitoring"]
            prom["Prometheus"] --> graf["Grafana"]
            kuma["Uptime Kuma"]
        end
        timer["systemd timers<br/>nightly backup · DuckDNS"]
        traefik --> api
        api --> emb
        api --> db
        prom -. scrape .-> api
        traefik --> graf & kuma
    end
    api -->|"HTTPS · retry on 429"| llm["LLM API<br/>Gemini · Claude · OpenAI"]
    timer -->|"pg_dump · instance principal"| os[("OCI Object Storage<br/>7-day retention")]
    timer -->|A record| duck["DuckDNS"]
```

**Request path:** Traefik terminates TLS and routes everything except `/metrics` to the app.
Uploads are validated (type, magic bytes, size, page count), parsed with `pypdf`, and chunked
per page, so every citation has an exact page number. Chunks are embedded locally and stored
with an HNSW cosine index. A question is embedded and the top-k chunks above a score threshold
are retrieved. If none are relevant, the LLM **isn't called at all**, which saves quota.
Otherwise a grounded prompt goes to the LLM and the answer comes back with cited sources.

## CI/CD

```mermaid
flowchart TB
    pr([Pull request]) --> ci
    push([Push to main]) --> ci
    subgraph ci["CI gates (ci.yml, reused by cd.yml)"]
        direction LR
        lint["ruff + shellcheck"]
        test["pytest<br/>real pgvector + real model"]
        docker["docker build<br/>offline smoke test<br/>Trivy image + IaC<br/>(fail on HIGH/CRITICAL)"]
        tf["terraform fmt/validate<br/>plan OCI + AWS (no creds)"]
        leaks["gitleaks"]
        drill["backup → restore drill"]
        compose["compose config"]
    end
    ci -->|main only| build["buildx amd64 + arm64<br/>→ GHCR :sha + :main<br/>SBOM + provenance"]
    build --> gate{"deploy secrets set?"}
    gate -->|no| skip(["deploy skipped<br/>(CI stays green)"])
    gate -->|yes| deploy
    subgraph deploy["deploy.sh over SSH"]
        direction TB
        d1["pull :sha"] --> d2["pre-deploy pg_dump"] --> d3["alembic upgrade head"] --> d4["recreate app"] --> d5{"/readyz 200<br/>within 90s?"}
        d5 -->|no| rb["auto-rollback to last good tag ❌"]
        d5 -->|yes| ok["record tag ✅"]
    end
    ok --> ext{"external https check<br/>version == sha?"}
    ext -->|no| rb2["deploy.sh --rollback ❌"]
    ext -->|yes| live(["live 🚀"])
```

All actions are pinned to commit SHAs. Trivy and gitleaks run as version-pinned CLI images, not
third-party actions. Dependabot keeps actions, Python deps, the base image and providers current.

## Quickstart (local, about 3 minutes)

Requirements: Docker, [uv](https://docs.astral.sh/uv/), make.

```bash
git clone https://github.com/samiselim/docchat-production && cd docchat-production
make up          # app + Postgres/pgvector + Prometheus + Grafana + Uptime Kuma
open http://localhost:8000          # upload samples/platform-handbook.pdf and ask away
```

![make up, upload, chat and readiness via curl](docs/assets/local-run.gif)

- With no `.env` the app runs in **mock LLM mode** with auth disabled. For real answers:
  `cp .env.example .env`, set `GEMINI_API_KEY` (free at <https://aistudio.google.com/apikey>)
  and `ADMIN_PASSWORD`, then run `make up` again.
- Grafana: <http://localhost:3000> (dashboard *docchat — service overview*) · Prometheus: :9090 · Uptime Kuma: :3001
- API: `POST /api/documents` (multipart), `GET /api/documents`, `POST /api/search`, `POST /api/chat`.
  Authenticate with `Authorization: Bearer <ADMIN_PASSWORD>`. OpenAPI docs are at `/docs`
  (disabled in production).

```bash
make help        # every target
make test        # pytest (starts Postgres if needed)
make ci          # lint + tests + Trivy + actionlint + shellcheck + gitleaks, same as CI
make backup-test # seed → backup → restore into scratch DB → compare counts
make tf-plan     # terraform plan for OCI and AWS with dummy credentials
```

![lint and 68 tests passing](docs/assets/tests.gif)

## Deploy guide

The short version is below. The click-by-click version, including the parts that need your
accounts, is in **[docs/SETUP_STEPS.md](docs/SETUP_STEPS.md)**.

1. **Accounts:** Oracle Cloud (Always Free), DuckDNS subdomain and token, Gemini API key.
2. **Infra:** fill `infra/oci/terraform.tfvars`, then `make oci-apply`. This creates the VCN,
   security list (22/80/443), the A1 VM (2 OCPU / 12 GB), the backup bucket with a 7-day
   lifecycle, and an instance-principal policy. It retries automatically on *"Out of host
   capacity"*. If A1 stays unavailable, `instance_shape = "VM.Standard.E5.Flex"` gives a
   temporary, **billable** AMD64 fallback; see [SETUP_STEPS §4b](docs/SETUP_STEPS.md#4b-temporary-fallback-amd64-vmstandarde5flex-billable).
3. **cloud-init** hardens the box on first boot: a `deploy` user (docker group, no sudo), SSH
   keys only (no root, no passwords), fail2ban, unattended security upgrades with a 04:30
   reboot window, Docker CE, host firewall rules for 80/443, a DuckDNS updater, and a nightly
   backup timer.
4. **GitHub:** set secrets `DEPLOY_HOST`, `DEPLOY_SSH_KEY`, `DEPLOY_KNOWN_HOSTS` and the
   variable `DEPLOY_DOMAIN`.
5. **Server env:** copy `.env.production.example` to `/opt/docchat/.env` and fill it in.
6. **Ship:** push to `main`. Until step 4 is done, the deploy job is *skipped*, not failed.

![terraform plan for OCI and AWS without any cloud account](docs/assets/terraform-plan.gif)

Guest Mode release and rollback: [docs/GUEST_MODE_DEPLOYMENT_RUNBOOK.md](docs/GUEST_MODE_DEPLOYMENT_RUNBOOK.md).

Day-2 operations (deploy, rollback, restore, rotating secrets, triage) are in
**[docs/RUNBOOK.md](docs/RUNBOOK.md)**. The record of the actual first production deployment
(A1 capacity incident, E5 fallback, backup and restore evidence, open items) is in
**[docs/OCI_PRODUCTION_DEPLOYMENT.md](docs/OCI_PRODUCTION_DEPLOYMENT.md)**.

## Observability

![Grafana dashboard: golden signals, latency by route, LLM latency and tokens](docs/assets/grafana.png)

| Signal | Source |
|---|---|
| Request rate, p95 latency, 5xx ratio per route | `http_requests_total`, `http_request_duration_seconds` (route templates, so no cardinality blow-up) |
| LLM latency, tokens in/out, errors by kind | `llm_request_duration_seconds`, `llm_tokens_total`, `llm_errors_total{kind="rate_limited"}` |
| RAG internals | `retrieval_duration_seconds`, `ingest_duration_seconds`, `chunks_ingested_total` |
| Edge | Traefik's Prometheus metrics (internal entrypoint only) |
| Alerts | `monitoring/prometheus/alerts.yml`: app down, 5xx > 5%, p95 > 1s, LLM rate-limited, LLM slow |
| External | Uptime Kuma: HTTPS keyword probe on `/readyz` and a **push heartbeat from the nightly backup** |
| Logs | One JSON object per line, with `request_id` (also returned as `X-Request-ID`) |

## Production checklist

- [x] Multi-stage image, non-root UID 10001, read-only root FS, `cap_drop: ALL`, `no-new-privileges`
- [x] Image scanned by Trivy in CI; build fails on fixable HIGH/CRITICAL (base packages patched at build)
- [x] Multi-arch (amd64 + arm64), tagged by git SHA, with SBOM and provenance attestations
- [x] Embedding model baked into the image; runs with `--network none` (verified in CI)
- [x] TLS via Let's Encrypt, HTTP→HTTPS redirect, HSTS, CSP, X-Frame-Options, nosniff
- [x] `/metrics` never routed publicly (Traefik rule; ALB rule on AWS)
- [x] Liveness (`/healthz`) separate from readiness (`/readyz`: DB and schema state)
- [x] Auth: constant-time password check, signed HttpOnly/Secure/SameSite=Lax cookie, login rate limit
- [x] Rate limiting in the app (per IP) and at the edge (Traefik); upload size limit enforced before parsing
- [x] Secrets only in env and GitHub secrets; `.env*` gitignored; gitleaks gate in CI
- [x] Production refuses to start without strong `ADMIN_PASSWORD` / `SESSION_SECRET`
- [x] Migrations in transactions, run before the app switch, expand/contract policy
- [x] Deploy readiness gate and automatic rollback (verified locally with a deliberately broken image)
- [x] Pre-deploy DB snapshot, nightly off-site backup, 7-day retention, restore drill in CI
- [x] SSH keys only, fail2ban, unattended upgrades, least-privilege deploy user, instance principal (no cloud keys on the VM)
- [x] Bounded log files, Prometheus retention capped, container memory limits
- [ ] Remote Terraform state (local by default; see SETUP_STEPS §10)
- [ ] Alertmanager paging (Uptime Kuma covers external paging at this scale)
- [ ] Multi-replica app (the in-process rate limiter would need Redis)

## Engineering decisions

| Decision | Why | Trade-off |
|---|---|---|
| **Single VM + Docker Compose** instead of Kubernetes | Fits the Always Free footprint. Compose, Traefik and systemd cover TLS, restarts, health and timers. Operational surface stays small. | No self-healing across nodes. The AWS module shows the managed-orchestrator path. |
| **Local CPU embeddings** (fastembed, ONNX, 384-d) | No embedding API quota or cost; works offline; a few seconds per typical PDF on 2 ARM cores | English-centric small model; ~700 MB image |
| **pgvector in the same Postgres** | One database to back up, migrate and monitor; HNSW is plenty at this scale | Not a dedicated vector DB. Re-evaluate past ~1M chunks. |
| **Page-scoped chunking** | Every chunk has exactly one page, so citations are precise | Sentences spanning a page break are split |
| **Raw HTTPS for LLMs** instead of three SDKs | One retry/backoff path for all providers, a smaller image, and trivial mocking with `httpx.MockTransport` | Request shapes are maintained by hand, but they're small |
| **Skip the LLM when retrieval finds nothing** | Saves free-tier quota and prevents ungrounded answers | A low `MIN_SCORE` can suppress valid but weakly worded questions |
| **HTMX** frontend | Server-rendered, no build step, CSP-friendly (no inline JS, no eval) | Less interactive than an SPA |
| **Readiness passes when the schema is *ahead*** | After a rollback, the old build must report ready on the newer schema | Requires expand/contract migrations (documented) |
| **Deploy over SSH with a script** instead of a GitOps agent | Simple, auditable, and works with skip-until-configured CI | Push-based; the runner needs SSH access |
| **Instance principal for backups** | No long-lived cloud keys on the server | OCI-specific |
| **NAT-less Fargate on AWS** (public subnets + strict SGs) | Saves about $32/month for a NAT gateway | Tasks have public IPs (still only reachable from the ALB) |

## Cost

| Component | OCI path | AWS path (eu-central-1, on-demand, approx.) |
|---|---|---|
| Compute | A1.Flex 2 OCPU / 12 GB: **$0** (Always Free) | Fargate ARM 1 vCPU / 2 GB, 24×7: ~$29 |
| Load balancer / TLS | Traefik + Let's Encrypt on the VM: **$0** | ALB: ~$20 · ACM: $0 |
| Database | Postgres container on the VM: **$0** | RDS db.t4g.micro + 20 GB gp3: ~$15 (free-tier credits may apply to new accounts) |
| Storage / backups | 50 GB boot + Object Storage (≤ 20 GB free): **$0** | RDS automated backups: ~$0–2 |
| Public IPv4 | included: **$0** | 3 addresses × $3.65: ~$11 |
| Secrets / logs / metrics | .env + self-hosted Grafana/Prometheus: **$0** | Secrets Manager ~$1.20 · CloudWatch ~$3 |
| DNS | DuckDNS: **$0** | Route 53 zone: $0.50 (optional) |
| Registry + CI | GHCR + Actions (public repo): **$0** | same: $0 |
| LLM | Gemini free tier: **$0** | same: $0 |
| **Total** | **$0 / month** | **≈ $80 / month** |

AWS figures are list-price estimates as of late 2026. Check them with the
[AWS Pricing Calculator](https://calculator.aws/). The AWS module is **never applied** by this
repo; CI runs `terraform plan` with mock credentials only.

## Repository layout

```
app/                 FastAPI app (api, ui, rag, retrieval, embeddings, llm, security, observability)
migrations/          Alembic (0001 schema, 0002 pgvector + HNSW)
tests/               68 pytest tests; LLM mocked, real Postgres/pgvector
scripts/             deploy.sh · backup.sh · restore.sh · test-backup-restore.sh · tf-plan-offline.sh · oci-apply-retry.sh
infra/oci/           Terraform: Always Free VM, network, backup bucket, IAM, cloud-init
infra/aws/           Terraform: ECS Fargate + ALB + RDS (plan-only)
monitoring/          Prometheus config + alerts, Grafana provisioning + dashboard
docker-compose*.yml  local · production · monitoring overlay
docs/                SPEC · SETUP_STEPS · RUNBOOK · DEMO_SCRIPT · VHS tapes · assets
```

## License

[MIT](LICENSE)
