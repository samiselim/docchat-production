# 90-second demo video script

**Goal:** show that this is a *production service*, not a notebook demo.
**Setup before recording:** stack running (`make up`) or the live URL, sample PDF ready
(`samples/platform-handbook.pdf`), Grafana with some traffic, GitHub Actions tab open,
terminal with a large font.

| Time | Screen | Voice-over |
|---|---|---|
| 0:00–0:08 | README hero (title + demo GIF) | "This is docchat: chat with your PDFs, deployed like a real production service, for zero dollars a month." |
| 0:08–0:25 | App: log in, upload the handbook, ask "What happens if a deploy fails its health check?", expand the source | "Upload a PDF. It's parsed, chunked and embedded locally on the CPU, so no embedding API quota. Answers are grounded in the document and cite the exact page." |
| 0:25–0:37 | Architecture Mermaid diagram in the README | "It runs on one Oracle Cloud Always Free ARM VM. Traefik handles HTTPS with Let's Encrypt, FastAPI is the app, and Postgres with pgvector stores the vectors. The LLM is pluggable: Gemini's free tier by default, or Claude or OpenAI." |
| 0:37–0:55 | GitHub Actions: a green CD run, expand the jobs | "Every pull request goes through lint, tests against real pgvector, a Trivy scan that blocks high CVEs, Terraform validate and plan, gitleaks, and a backup-and-restore drill. Merging to main builds an amd64 and arm64 image and deploys over SSH." |
| 0:55–1:07 | Terminal: `deploy.sh broken` output showing "readiness gate failed… rolling back… rollback complete" | "Deploys run migrations, then must pass a readiness gate. If they don't, the previous version comes back automatically." |
| 1:07–1:20 | Grafana dashboard, then Uptime Kuma | "Prometheus and Grafana track request rate, p95 latency, errors, and LLM latency and tokens. Uptime Kuma pages me, including when the nightly backup to object storage doesn't report in." |
| 1:20–1:30 | `terraform-plan.gif` and the cost table | "Everything is Terraform, with a second module for the same app on AWS Fargate, so you can compare: zero dollars on Oracle versus about eighty a month on AWS. Link's in the description." |

**Recording tips:** 1080p, 125% zoom, hide bookmarks, and use a fresh browser profile so no
personal data shows. Show real logs. Cut, don't speed up.
