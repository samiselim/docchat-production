.DEFAULT_GOAL := help
SHELL := /bin/bash

help: ## Show targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-16s\033[0m %s\n",$$1,$$2}'

install: ## Install deps with uv
	uv sync

up: ## Run the full stack locally
	docker compose up -d --build
	@echo "App: http://localhost:8000"

down: ## Stop the local stack
	docker compose down

logs: ## Tail logs
	docker compose logs -f

db: ## Start only Postgres (for tests / local dev)
	docker compose up -d --wait db

migrate: ## Apply DB migrations to the local stack
	docker compose run --rm app alembic upgrade head

test: db ## Run tests (needs Postgres)
	uv run pytest

lint: ## Lint + format check
	uv run ruff check .
	uv run ruff format --check .
