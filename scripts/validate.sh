#!/usr/bin/env bash
# One-stop verification gate. Runs WITHOUT any live infrastructure:
#   1. pytest          -- unit + dashboard catalog tests (pure python)
#   2. promtool        -- Prometheus recording/alert rule unit tests + lint
#   3. compose lint    -- docker compose config sanity (if docker present)
#
# Promtool is not a pip package, so it runs from the prom/prometheus image when
# the binary isn't on PATH. Override the image (e.g. for air-gapped preloaded
# images) with: PROM_IMAGE=prom/prometheus:v3.1.0 ./scripts/validate.sh
set -u
cd "$(dirname "$0")/.."
ROOT="$(pwd)"
PROM_IMAGE="${PROM_IMAGE:-prom/prometheus:latest}"
FAILED=0
step() { printf '\n\033[1m== %s ==\033[0m\n' "$1"; }
ok() { printf '\033[32mOK\033[0m %s\n' "$1"; }
fail() { printf '\033[31mFAIL\033[0m %s\n' "$1"; FAILED=1; }

# --- pick a python ----------------------------------------------------------
if [ -x "$ROOT/.venv/bin/python" ]; then PY="$ROOT/.venv/bin/python"; else PY="python3"; fi

# --- 1. pytest --------------------------------------------------------------
step "pytest (unit + dashboards)"
if "$PY" -m pytest; then ok "pytest"; else fail "pytest"; fi

# --- 2. promtool ------------------------------------------------------------
# Resolve how to run promtool: local binary, docker image, or skip.
# Docker mode requires a RUNNING daemon (the CLI alone is not enough).
PROMTOOL_MODE=none
if command -v promtool >/dev/null 2>&1; then
  PROMTOOL_MODE=local
elif command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  PROMTOOL_MODE=docker
fi

# The prom/prometheus image entrypoint is `prometheus`, so promtool runs need
# --entrypoint promtool.
# Rule/test files live in the repo -> mount repo at /work.
run_promtool_repo() {
  if [ "$PROMTOOL_MODE" = local ]; then promtool "$@";
  else docker run --rm --entrypoint promtool -v "$ROOT":/work -w /work "$PROM_IMAGE" "$@"; fi
}
# check config needs the real container layout (prometheus.yml uses
# /etc/prometheus/... paths) -> mount the prometheus dir there.
run_promtool_promdir() {
  if [ "$PROMTOOL_MODE" = local ]; then promtool "$@";
  else docker run --rm --entrypoint promtool -v "$ROOT/prometheus":/etc/prometheus "$PROM_IMAGE" "$@"; fi
}

step "promtool (rule lint + unit tests)"
if [ "$PROMTOOL_MODE" = none ]; then
  printf 'SKIP  promtool unavailable (no promtool binary and no running docker daemon)\n'
else
  # Lint rule files if any exist.
  if ls prometheus/rules/*.yml >/dev/null 2>&1; then
    if run_promtool_repo check rules prometheus/rules/*.yml; then ok "check rules"; else fail "check rules"; fi
  else
    printf 'SKIP  no rule files yet (prometheus/rules/*.yml)\n'
  fi
  # Run rule unit tests if any exist.
  if ls tests/rules/*_test.yaml >/dev/null 2>&1; then
    if run_promtool_repo test rules tests/rules/*_test.yaml; then ok "test rules"; else fail "test rules"; fi
  else
    printf 'SKIP  no rule unit tests yet (tests/rules/*_test.yaml)\n'
  fi
  # Lint the scrape config (local layout differs; only meaningful in container layout).
  if [ "$PROMTOOL_MODE" = docker ] && [ -f prometheus/prometheus.yml ]; then
    if run_promtool_promdir check config /etc/prometheus/prometheus.yml; then ok "check config"; else fail "check config"; fi
  fi
fi

# --- 3. compose lint --------------------------------------------------------
step "docker compose config"
if command -v docker >/dev/null 2>&1 && [ -f docker-compose.yml ]; then
  if docker compose -f docker-compose.yml config >/dev/null; then ok "compose config"; else fail "compose config"; fi
else
  printf 'SKIP  docker not available or no docker-compose.yml\n'
fi

step "summary"
if [ "$FAILED" -eq 0 ]; then ok "all checks passed"; else fail "one or more checks failed"; fi
exit "$FAILED"
