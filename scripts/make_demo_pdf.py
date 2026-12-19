# ruff: noqa: E501  (long prose strings are the document content)
"""Generate app/demo/introduction-to-kubernetes-and-devops.pdf, the built-in guest demo document.

Original educational content written for this project (no third-party text). Re-run after
editing the content; the app re-indexes the demo automatically when the file's hash changes.

    uv run python scripts/make_demo_pdf.py
"""

from datetime import UTC, datetime
from pathlib import Path

from fpdf import FPDF

TITLE = "Introduction to Kubernetes and DevOps"
OUT = (
    Path(__file__).resolve().parent.parent
    / "app"
    / "demo"
    / "introduction-to-kubernetes-and-devops.pdf"
)

# Each section: (heading, [paragraphs or "- bullet" lines]). Plain Latin-1 text only.
SECTIONS: list[tuple[str, list[str]]] = [
    (
        "1. What Is DevOps?",
        [
            "DevOps is a set of practices and a culture that brings software development (Dev) "
            "and IT operations (Ops) together so that teams can deliver changes quickly, safely "
            "and repeatedly. Instead of developers handing finished code to a separate operations "
            "team, one team shares responsibility for building, releasing and running a service.",
            "The core ideas are often summarised as CALMS:",
            "- Culture: shared ownership of outcomes, blameless post-incident reviews.",
            "- Automation: builds, tests, infrastructure and deployments run without manual steps.",
            "- Lean: small batches of change, short feedback loops, limited work in progress.",
            "- Measurement: decisions are based on data such as deployment frequency and error rates.",
            "- Sharing: knowledge, tools and on-call duties are spread across the team.",
            "The DORA research programme popularised four delivery metrics: deployment frequency, "
            "lead time for changes, change failure rate and time to restore service. High-performing "
            "teams deploy often, recover quickly and keep failure rates low at the same time - speed "
            "and stability are not a trade-off when the process is automated.",
        ],
    ),
    (
        "2. CI/CD Fundamentals",
        [
            "Continuous Integration (CI) means every change is merged into a shared branch frequently "
            "and verified automatically. A CI pipeline typically checks out the code, installs "
            "dependencies, runs linters and unit tests, builds an artifact such as a container image, "
            "and scans it for known vulnerabilities. If any step fails, the change is not merged.",
            "Continuous Delivery extends CI so that every successful build is releasable: the "
            "artifact is versioned, stored in a registry and can be deployed with one action. "
            "Continuous Deployment goes one step further and releases every passing change to "
            "production automatically.",
            "A typical pipeline has these stages:",
            "- Source: a pull request or a push to the main branch triggers the pipeline.",
            "- Build: compile or package the application; build a container image tagged with the "
            "git commit SHA so every release is traceable.",
            "- Test: unit tests, integration tests against real dependencies, security scans.",
            "- Release: push the immutable artifact to a registry.",
            "- Deploy: roll the new version out, run database migrations, and check health.",
            "- Verify and roll back: if health checks fail, return automatically to the previous "
            "known-good version.",
            "Good pipelines are fast, deterministic and identical for every change. Secrets are "
            "injected at run time from a secret store, never committed to the repository.",
        ],
    ),
    (
        "3. Containers and Docker",
        [
            "A container packages an application together with its runtime, libraries and "
            "configuration defaults, and runs it as an isolated process on a shared operating-system "
            "kernel. Linux namespaces isolate what a process can see (processes, network, mounts) "
            "and control groups (cgroups) limit what it can use (CPU, memory). Because containers "
            "share the host kernel, they start in seconds and are far lighter than virtual machines.",
            "Docker popularised a simple workflow: a Dockerfile describes how to build an image, "
            "an image is an immutable, layered file system plus metadata, and a container is a "
            "running instance of an image. Images are stored in registries and pulled by tag or "
            "digest.",
            "Production-grade images follow a few rules:",
            "- Use multi-stage builds so compilers and build tools never reach the final image.",
            "- Run as a non-root user and, where possible, with a read-only root file system.",
            "- Pin base images and rebuild regularly to pick up security fixes.",
            "- Keep one main process per container and log to standard output.",
            "- Build for every CPU architecture you deploy to, for example amd64 and arm64.",
        ],
    ),
    (
        "4. Kubernetes Architecture",
        [
            "Kubernetes is an open-source platform that runs containers across a cluster of machines "
            "and continuously drives the cluster towards the desired state you declare. A cluster has "
            "two parts: the control plane, which makes decisions, and worker nodes, which run the "
            "workloads.",
            "Control plane components:",
            "- kube-apiserver: the front door of the cluster. Every client, including kubectl and "
            "the other components, reads and writes state through its REST API.",
            "- etcd: a consistent, highly available key-value store that holds all cluster state.",
            "- kube-scheduler: assigns newly created Pods to nodes based on resource requests, "
            "affinity rules, taints and tolerations.",
            "- kube-controller-manager: runs control loops (controllers) that compare desired and "
            "actual state and act to close the gap, for example creating replacement Pods.",
            "- cloud-controller-manager: integrates with a cloud provider for load balancers, routes "
            "and node lifecycle.",
            "Node components:",
            "- kubelet: the agent on each node that starts and monitors the containers of its Pods.",
            "- Container runtime: software such as containerd that actually runs containers.",
            "- kube-proxy: programs node networking so Service virtual IPs reach the right Pods.",
            "This design is declarative: you describe what you want in YAML manifests, and "
            "controllers keep reconciling until reality matches, even after node failures.",
        ],
    ),
    (
        "5. Pods, Deployments and Services",
        [
            "A Pod is the smallest deployable unit in Kubernetes: one or more containers that share "
            "a network namespace (one IP address) and can share storage volumes. Pods are ephemeral; "
            "when a Pod dies it is replaced by a new Pod with a new IP, not restarted in place.",
            "A ReplicaSet keeps a specified number of identical Pods running. You rarely create "
            "ReplicaSets directly; instead you create a Deployment, which manages ReplicaSets for "
            "you and adds rolling updates and rollbacks. Changing the Pod template, for example the "
            "image tag, makes the Deployment create a new ReplicaSet and shift Pods to it gradually, "
            "controlled by maxSurge and maxUnavailable. Readiness probes ensure traffic only reaches "
            "Pods that are ready, and 'kubectl rollout undo' returns to the previous revision.",
            "A Service gives a stable virtual IP and DNS name to a changing set of Pods selected by "
            "labels, and load-balances traffic across them. Common types are:",
            "- ClusterIP: reachable only inside the cluster (the default).",
            "- NodePort: exposes the Service on a port of every node.",
            "- LoadBalancer: asks the cloud provider for an external load balancer.",
            "For HTTP routing by host name or path, an Ingress (or the newer Gateway API) sits in "
            "front of Services and usually terminates TLS.",
        ],
    ),
    (
        "6. StatefulSets versus Deployments",
        [
            "Deployments are designed for stateless applications: every replica is interchangeable, "
            "Pods get random names, can be created in parallel and share the same volume template "
            "only if you configure a shared volume yourself.",
            "StatefulSets are designed for stateful applications such as databases and message "
            "brokers, where each replica has an identity. Key differences:",
            "- Stable identity: Pods are named in order (db-0, db-1, db-2) and keep their names "
            "when rescheduled.",
            "- Stable storage: volumeClaimTemplates give each Pod its own PersistentVolumeClaim, "
            "which follows the Pod across restarts and is not deleted when the Pod is.",
            "- Stable network names: combined with a headless Service, each Pod gets its own DNS "
            "name, for example db-0.db.default.svc.cluster.local.",
            "- Ordered operations: by default Pods are created, scaled and updated one at a time in "
            "order, which suits leader election and replication setups.",
            "Rule of thumb: use a Deployment for web servers and APIs, a StatefulSet when each "
            "replica needs its own persistent data or identity. Many teams still prefer a managed "
            "database service over running databases in Kubernetes at all.",
        ],
    ),
    (
        "7. Infrastructure as Code and Terraform",
        [
            "Infrastructure as Code (IaC) manages servers, networks, databases and DNS through "
            "versioned configuration files instead of manual console clicks. Changes are reviewed in "
            "pull requests, reproducible across environments and auditable through git history.",
            "Terraform is a widely used IaC tool. You describe resources in HCL; providers translate "
            "them into API calls for clouds and services. The core workflow is:",
            "- terraform init: download providers and configure the state backend.",
            "- terraform plan: compare the configuration with the recorded state and real "
            "infrastructure, and show what would be created, changed or destroyed.",
            "- terraform apply: perform the planned changes after review.",
            "Terraform records what it manages in a state file. Treat state as sensitive, store it "
            "in a remote backend with locking for team use, and never edit it by hand. Variables "
            "and modules make configurations reusable; lifecycle rules such as prevent_destroy or "
            "ignore_changes protect critical resources from accidental replacement. Always read "
            "the plan before applying: a single changed attribute can force a resource to be "
            "destroyed and recreated.",
        ],
    ),
    (
        "8. Monitoring and Observability",
        [
            "Monitoring tells you when something is wrong; observability helps you understand why. "
            "The three classic signals are:",
            "- Metrics: numeric time series such as request rate, latency percentiles, error ratio "
            "and CPU usage. Prometheus scrapes them from /metrics endpoints and stores them for "
            "querying and alerting; Grafana visualises them on dashboards.",
            "- Logs: timestamped event records. Structured JSON logs with a request ID make it easy "
            "to follow one request across services.",
            "- Traces: the path of a single request through many services, with timing for each "
            "step, often collected with OpenTelemetry.",
            "Google's SRE practice suggests watching the four golden signals: latency, traffic, "
            "errors and saturation. Define Service Level Objectives (SLOs), for example '99.5% of "
            "requests succeed within 500 ms over 30 days', and alert on symptoms that users feel "
            "rather than on every internal cause. Keep metric labels low-cardinality: never use user "
            "IDs or session IDs as labels. External uptime checks catch failures that internal "
            "monitoring cannot see, such as DNS or certificate problems.",
        ],
    ),
    (
        "9. A Practical Production Deployment Example",
        [
            "Consider a small document-chat web application that must run reliably on a single "
            "cloud virtual machine. A pragmatic production setup looks like this:",
            "- Infrastructure: Terraform creates the network, firewall rules (ports 22, 80 and 443), "
            "the virtual machine and an object-storage bucket for backups.",
            "- Bootstrap: cloud-init creates a non-root deploy user, enforces SSH keys only, "
            "installs Docker, fail2ban and automatic security updates.",
            "- Delivery: on every merge, CI runs tests and security scans, builds a multi-architecture "
            "image tagged with the commit SHA and pushes it to a registry.",
            "- Deployment: the pipeline connects over SSH, pulls the new image, takes a database "
            "snapshot, runs migrations, restarts the application and polls a readiness endpoint. "
            "If readiness fails, it automatically switches back to the previous image.",
            "- Edge: a reverse proxy such as Traefik obtains Let's Encrypt certificates, redirects "
            "HTTP to HTTPS and applies rate limits.",
            "- Data: PostgreSQL with a nightly backup to object storage and a documented, rehearsed "
            "restore procedure.",
            "- Operations: Prometheus and Grafana for metrics, an uptime monitor for external "
            "checks, and a runbook that explains deploy, rollback, restore and secret rotation.",
            "The same principles scale up to Kubernetes: declarative configuration, immutable "
            "images, automated checks, observability and a tested path back to a known-good state.",
        ],
    ),
    (
        "10. Key Takeaways",
        [
            "- DevOps is shared ownership plus automation, measured by delivery and stability metrics.",
            "- CI/CD turns every change into a tested, traceable, deployable artifact.",
            "- Containers package applications consistently; Kubernetes runs them declaratively.",
            "- Use Deployments for stateless services and StatefulSets for stateful ones.",
            "- Manage infrastructure as code, review plans, and protect state.",
            "- Observe systems through metrics, logs and traces, and alert on user-facing symptoms.",
            "- Always keep a rehearsed way to roll back and to restore data.",
        ],
    ),
]


class DemoPDF(FPDF):
    def footer(self) -> None:
        self.set_y(-15)
        self.set_font("Helvetica", size=8)
        self.set_text_color(120, 120, 120)
        self.cell(0, 10, f"{TITLE} - DocChat sample document - page {self.page_no()}", align="C")


def build() -> bytes:
    pdf = DemoPDF()
    pdf.set_title(TITLE)
    pdf.set_author("DocChat demo")
    # Fixed date => byte-identical output => stable SHA-256 => no needless re-indexing.
    pdf.set_creation_date(datetime(2026, 12, 19, tzinfo=UTC))
    pdf.set_auto_page_break(auto=True, margin=20)

    pdf.add_page()
    pdf.ln(60)
    pdf.set_font("Helvetica", "B", 24)
    pdf.multi_cell(0, 12, TITLE, align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(6)
    pdf.set_font("Helvetica", size=13)
    pdf.multi_cell(
        0,
        8,
        "An original, introductory guide to modern software delivery",
        align="C",
        new_x="LMARGIN",
        new_y="NEXT",
    )
    pdf.ln(4)
    pdf.set_font("Helvetica", "I", 10)
    pdf.multi_cell(
        0,
        6,
        "Sample document bundled with DocChat for demonstration purposes.",
        align="C",
        new_x="LMARGIN",
        new_y="NEXT",
    )

    for heading, paragraphs in SECTIONS:
        pdf.add_page()
        pdf.set_font("Helvetica", "B", 16)
        pdf.set_text_color(30, 60, 140)
        pdf.multi_cell(0, 9, heading, new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(0, 0, 0)
        pdf.ln(2)
        pdf.set_font("Helvetica", size=11)
        for para in paragraphs:
            if para.startswith("- "):
                pdf.set_x(pdf.l_margin + 6)
                pdf.multi_cell(0, 6, "-  " + para[2:], new_x="LMARGIN", new_y="NEXT")
            else:
                pdf.multi_cell(0, 6, para, new_x="LMARGIN", new_y="NEXT")
                pdf.ln(2)
    return bytes(pdf.output())


if __name__ == "__main__":
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_bytes(build())
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes)")
