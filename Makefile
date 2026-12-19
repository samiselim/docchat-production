.DEFAULT_GOAL := help
SHELL := /bin/bash

help: ## Show targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-16s\033[0m %s\n",$$1,$$2}'

install: ## Install deps with uv
	uv sync

up: ## Run everything locally: app, Postgres, Prometheus, Grafana, Uptime Kuma
	docker compose --profile monitoring up -d --build --wait
	@echo ""
	@echo "  App          http://localhost:8000"
	@echo "  Grafana      http://localhost:3000   (admin / admin)"
	@echo "  Prometheus   http://localhost:9090"
	@echo "  Uptime Kuma  http://localhost:3001"

up-app: ## Run only app + Postgres
	docker compose up -d --build --wait

down: ## Stop the local stack (keeps data volumes)
	docker compose --profile monitoring down

clean: ## Stop the local stack AND delete local data volumes
	docker compose --profile monitoring down -v

logs: ## Tail logs
	docker compose --profile monitoring logs -f

db: ## Start only Postgres (for tests / local dev)
	docker compose up -d --wait db

migrate: ## Apply DB migrations to the local stack
	docker compose run --rm app alembic upgrade head

test: db ## Run tests (needs Postgres)
	uv run pytest

IMAGE_REPO ?= ghcr.io/samiselim/docchat-production
GIT_SHA    ?= $(shell git rev-parse --short=12 HEAD)
PLATFORMS  ?= linux/amd64,linux/arm64

image: ## Build the image for the local platform
	docker build --build-arg GIT_SHA=$(GIT_SHA) -t $(IMAGE_REPO):$(GIT_SHA) -t docchat:local .

image-multiarch: ## Build amd64+arm64 with buildx and push to GHCR (needs `docker login ghcr.io`)
	docker buildx build --platform $(PLATFORMS) --build-arg GIT_SHA=$(GIT_SHA) \
		-t $(IMAGE_REPO):$(GIT_SHA) --push .

scan: image ## Trivy scan (fails on fixable HIGH/CRITICAL)
	trivy image --severity HIGH,CRITICAL --ignore-unfixed --exit-code 1 $(IMAGE_REPO):$(GIT_SHA)

ci: lint test scan ## Run the same gates as CI, locally
	docker run --rm -v "$$PWD:/repo" -w /repo rhysd/actionlint:latest
	docker run --rm -v "$$PWD:/mnt" -w /mnt koalaman/shellcheck:stable scripts/*.sh
	docker run --rm -v "$$PWD:/repo" ghcr.io/gitleaks/gitleaks:v8.30.1 git /repo --redact --exit-code 1

backup: ## Backup the local DB (local-only dump under backups/)
	COMPOSE_FILE=docker-compose.yml scripts/backup.sh

restore-latest: ## Restore the newest local dump into a scratch DB and verify it
	COMPOSE_FILE=docker-compose.yml scripts/restore.sh --latest

backup-test: ## End-to-end backup -> restore drill on the local stack
	scripts/test-backup-restore.sh

# ---------------------------------------------------------------- infrastructure
tf-plan: ## Offline terraform plan for OCI + AWS (dummy values, no account needed)
	scripts/tf-plan-offline.sh oci
	scripts/tf-plan-offline.sh aws

oci-plan: ## Real plan against your OCI tenancy (needs infra/oci/terraform.tfvars)
	terraform -chdir=infra/oci init -input=false
	terraform -chdir=infra/oci plan

oci-apply: ## Create the OCI VM (retries "Out of host capacity")  [costs: $0 Always Free]
	scripts/oci-apply-retry.sh

destroy: ## Tear down ALL cloud resources (OCI VM, network, backup bucket)
	@read -r -p "Destroy OCI infrastructure? Type 'destroy' to confirm: " ans && [ "$$ans" = destroy ]
	terraform -chdir=infra/oci destroy

gifs: ## Re-render terminal GIFs with charmbracelet/vhs (needs vhs + ttyd; stack running)
	for t in tests terraform-plan local-run; do vhs docs/tapes/$$t.tape; done

lint: ## Lint + format check
	uv run ruff check .
	uv run ruff format --check .
