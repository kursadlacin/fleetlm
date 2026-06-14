#!/usr/bin/env bash
# Run the accounting integration tests against a THROWAWAY, seeded PostgreSQL.
#
# This is the one thing the offline gate cannot cover: that the quoted-identifier
# SQL, the SpendLogs<->VerificationToken join, make_interval(), and the camelCase
# "startTime" actually work against a real Postgres (the prod DB is air-gapped).
# It spins up postgres in Docker, seeds it with the dev init.sql, runs pytest,
# and always tears the container down.
#
# Usage:  ./scripts/test_integration.sh          (needs a running Docker daemon)
#         PG_IMAGE=postgres:16 ./scripts/test_integration.sh
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$(pwd)"

PG_IMAGE="${PG_IMAGE:-postgres:16-alpine}"
NAME="llmobs-it-$$"
PORT="${PG_PORT:-55432}"   # high port to avoid clashing with a local Postgres
DSN="postgresql://litellm:litellm@localhost:${PORT}/litellm"
PY="$ROOT/.venv/bin/python"; [ -x "$PY" ] || PY="python3"

if ! docker info >/dev/null 2>&1; then
  echo "SKIP: Docker daemon not running (integration test needs a real Postgres)"; exit 0
fi

cleanup() { docker rm -f "$NAME" >/dev/null 2>&1 || true; }
trap cleanup EXIT

echo "== starting $PG_IMAGE as $NAME on :$PORT =="
docker run -d --name "$NAME" \
  -e POSTGRES_USER=litellm -e POSTGRES_PASSWORD=litellm -e POSTGRES_DB=litellm \
  -p "${PORT}:5432" \
  -v "$ROOT/mocks/seed_litellm/init.sql":/docker-entrypoint-initdb.d/init.sql:ro \
  "$PG_IMAGE" >/dev/null

echo -n "== waiting for readiness "
for _ in $(seq 1 30); do
  if docker exec "$NAME" pg_isready -U litellm -d litellm >/dev/null 2>&1; then echo "ok"; break; fi
  echo -n "."; sleep 1
done
# initdb seeds asynchronously right after readiness; wait until rows are present.
for _ in $(seq 1 15); do
  n=$(docker exec "$NAME" psql -U litellm -d litellm -tAc 'SELECT count(*) FROM "LiteLLM_SpendLogs";' 2>/dev/null || echo 0)
  [ "${n:-0}" -gt 0 ] && { echo "== seeded: $n spend-log rows =="; break; }
  sleep 1
done

echo "== pytest tests/integration =="
TEST_LITELLM_DSN="$DSN" "$PY" -m pytest tests/integration -v
