"""Generate samples/platform-handbook.pdf — a small demo document for local runs and GIFs."""

from pathlib import Path

from fpdf import FPDF

PAGES = {
    "1. Architecture": (
        "The platform runs on a single Oracle Cloud Always Free ARM instance with 2 OCPUs and "
        "12 GB of memory. Traefik terminates TLS using Let's Encrypt certificates and routes "
        "traffic to the FastAPI application. Documents and their vector embeddings are stored in "
        "PostgreSQL with the pgvector extension, using an HNSW index for cosine similarity search."
    ),
    "2. Deployments": (
        "Every merge to main builds a multi-architecture container image tagged with the git "
        "commit SHA and pushes it to GitHub Container Registry. The pipeline deploys over SSH, "
        "runs database migrations, and checks the /readyz endpoint. If the health check fails "
        "for 60 seconds, the deploy script automatically rolls back to the previous image tag."
    ),
    "3. Backups": (
        "A nightly job runs pg_dump in custom format and uploads the archive to OCI Object "
        "Storage. Backups are retained for 7 days; older objects are deleted by the backup "
        "script. Restores are tested regularly by loading the latest dump into a scratch "
        "database and verifying the row counts of the documents and chunks tables."
    ),
    "4. On-call": (
        "Alerts fire when the p95 request latency exceeds 2 seconds for 5 minutes, when the "
        "5xx error ratio exceeds 5 percent, or when Uptime Kuma reports the site as down. The "
        "on-call engineer acknowledges within 15 minutes and follows the runbook. Secrets are "
        "rotated every 90 days, starting with the admin password and the LLM API key."
    ),
}


def main() -> None:
    pdf = FPDF()
    pdf.set_title("Platform Handbook")
    for title, body in PAGES.items():
        pdf.add_page()
        pdf.set_font("Helvetica", "B", 16)
        pdf.multi_cell(0, 10, title, new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", size=11)
        pdf.multi_cell(0, 6, body, new_x="LMARGIN", new_y="NEXT")
    out = Path(__file__).resolve().parent.parent / "samples" / "platform-handbook.pdf"
    out.write_bytes(bytes(pdf.output()))
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
