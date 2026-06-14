# fleetlm — developer entrypoints.
# Targets are thin wrappers so the internal-network operator and the external
# developer run the exact same commands.

PY ?= .venv/bin/python
PROM_IMAGE ?= prom/prometheus:latest

.PHONY: help venv test validate test-integration gen-targets up up-dev down down-clean logs clean

help:
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | \
	  awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

venv: ## Create .venv and install dev + exporter deps
	python3 -m venv .venv
	$(PY) -m pip install -q --upgrade pip
	$(PY) -m pip install -e ".[dev,exporter]"

test: ## Run the fast unit + dashboard tests
	$(PY) -m pytest

validate: ## Full offline gate: pytest + promtool + compose lint
	PROM_IMAGE=$(PROM_IMAGE) ./scripts/validate.sh

test-integration: ## Run accounting SQL against a throwaway seeded Postgres (needs Docker)
	./scripts/test_integration.sh

gen-targets: ## Render Prometheus file_sd + pinning info-metric from config/
	$(PY) -m fleetlm.pinning.gen_targets

up-dev: ## Bring up the full LOCAL stack with mocks (no real GPU needed)
	$(PY) -m fleetlm.pinning.gen_targets \
	  --targets config/dev/vllm_targets.dev.yml \
	  --dcgm-targets config/dev/dcgm_targets.dev.yml \
	  --pinning config/dev/gpu_pinning.dev.yml
	docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d --build

up: ## Bring up the stack against REAL targets (set LITELLM_DB_DSN; run gen-targets first)
	docker compose up -d

up-litellm: ## Real LiteLLM + Postgres + mock inference (validates accounting; needs internet)
	docker compose -f docker-compose.yml -f docker-compose.litellm.yml up -d --build

litellm-traffic: ## Create teams/keys and send requests through the real LiteLLM
	$(PY) scripts/litellm_traffic.py

down-litellm: ## Stop the LiteLLM verification stack
	docker compose -f docker-compose.yml -f docker-compose.litellm.yml down -v

down: ## Stop the stack (KEEPS the metrics DB + Grafana data)
	docker compose down

down-clean: ## Stop the stack AND DELETE all data volumes (metrics DB WIPED!)
	docker compose down -v

logs: ## Tail stack logs
	docker compose logs -f

clean: ## Remove venv and python caches
	rm -rf .venv .pytest_cache **/__pycache__ src/*.egg-info
