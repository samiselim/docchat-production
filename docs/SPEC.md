# docchat-production — Project Spec

"docchat-production": an AI document-chat (RAG) app deployed like a real production service.
The DevOps quality is the point; the AI part stays small and solid.

## APP
- FastAPI backend. Upload PDF -> extract text -> chunk -> embed -> Postgres + pgvector -> chat with RAG;
  answers cite the source chunks.
- LLM: provider-agnostic. Default Google Gemini API (free tier). Also Anthropic/OpenAI via LLM_PROVIDER env.
  Mock mode with no key. Retry on 429 with a clear user-facing error.
- Embeddings locally with fastembed (CPU, small model) so no API quota is needed.
- Minimal frontend with HTMX: upload, document list, chat.
- /healthz, /readyz, /metrics (Prometheus), JSON logs, rate limiting, upload size/type limits,
  single admin password auth via env.
- pytest tests (LLM mocked).

## INFRA ($0/month)
- Multi-stage Dockerfiles, non-root. docker-compose.yml (local) + docker-compose.prod.yml.
- Multi-arch images (amd64 + arm64) via buildx, pushed to GHCR.
- Traefik + Let's Encrypt SSL, HTTP->HTTPS.
- Terraform: Oracle Cloud Always Free — one VM.Standard.A1.Flex ARM instance (max 2 OCPU / 12 GB),
  VCN, security list (22/80/443), SSH key. Document "out of capacity" retries. DNS via DuckDNS.
  cloud-init: deploy user, SSH keys only, fail2ban, unattended-upgrades, Docker.
- GitHub Actions: PR -> ruff, pytest, docker build, trivy (fail on HIGH/CRITICAL), terraform fmt/validate, gitleaks.
  main -> build+push (tag = git sha), deploy over SSH, migrations, health check, auto-rollback on failure.
  The deploy job must skip cleanly (not fail) until deploy secrets exist, so CI stays green.
- Backups: nightly pg_dump to OCI Object Storage (Always Free), 7-day retention, restore script tested locally.
- Monitoring: Prometheus + Grafana (request rate, p95 latency, errors, LLM latency, tokens) + Uptime Kuma.
- Secondary Terraform module: same app on AWS ECS Fargate + ALB + RDS, validated with `terraform plan` in CI only.
  Cost table in README: OCI path vs AWS path.
- Secrets never committed; .env.example only. `make up` runs everything locally. `make destroy` tears down cloud.

## DELIVERABLES
- README: one-line value statement, demo GIF at top, Mermaid architecture + CI/CD diagrams, quickstart,
  deploy guide, production checklist, engineering decisions, cost table, MIT license.
- Terminal GIFs with charmbracelet vhs (local run, tests, terraform plan).
- docs/RUNBOOK.md (deploy, rollback, restore, rotate secrets), docs/DEMO_SCRIPT.md (90-second video script).

## MILESTONES (do all, in order)
0. Repo setup: uv + FastAPI + /healthz, Dockerfile, docker-compose with Postgres + pgvector
1. PDF upload -> extraction -> chunking
2. Local embeddings -> pgvector
3. Retrieval (similarity search, top-k)
4. LLM layer

> The original milestone list ended at 4. The remaining spec items are delivered as:
> 5. RAG chat with citations + HTMX frontend
> 6. Production hardening (auth, rate limit, limits, metrics, JSON logs, migrations)
> 7. Production compose + Traefik/Let's Encrypt + multi-arch images
> 8. CI/CD (GitHub Actions)
> 9. Terraform: OCI Always Free + cloud-init + DuckDNS
> 10. Backups + restore
> 11. Monitoring (Prometheus, Grafana, Uptime Kuma)
> 12. Terraform: AWS ECS Fargate alternative
> 13. Docs, runbook, demo script, VHS GIFs
