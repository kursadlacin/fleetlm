"""HTTP entrypoint for the LiteLLM accounting exporter.

Builds config from the environment, registers the collector, and serves
/metrics. Bind to an internal interface only (see README security notes).
"""

from __future__ import annotations

import time

from prometheus_client import REGISTRY, start_http_server

from .collector import AccountingCollector
from .config import ExporterConfig
from .repository import PostgresRepository


def main() -> None:
    cfg = ExporterConfig.from_env()
    repo = PostgresRepository(cfg.dsn)
    REGISTRY.register(
        AccountingCollector(
            repo,
            window_seconds=cfg.window_seconds,
            hash_display_chars=cfg.hash_display_chars,
            concurrency_window_seconds=cfg.concurrency_window_seconds,
        )
    )
    start_http_server(cfg.port)
    print(f"[litellm-accounting-exporter] serving :{cfg.port}/metrics (window={cfg.window_seconds}s)", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:  # pragma: no cover
        pass


if __name__ == "__main__":  # pragma: no cover
    main()
