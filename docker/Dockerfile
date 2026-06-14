# Single image for all Python services (mocks + accounting exporter).
# Mocks are dev/test-only; the exporter is the one production component.
FROM python:3.11-slim

WORKDIR /app

# Install dependencies first for better layer caching.
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir ".[exporter]"

# Config + scenarios are needed at runtime (resolved from the working dir).
COPY config ./config
COPY mocks ./mocks

# Default command is overridden per service in docker-compose.
CMD ["vllm-mock"]
