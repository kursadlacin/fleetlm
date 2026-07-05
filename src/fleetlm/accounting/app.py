"""HTTP entrypoint for the LiteLLM accounting exporter.

Builds config from the environment, registers the collector, and serves
/metrics. Bind to an internal interface only (see README security notes).
"""

from __future__ import annotations

import sys
import time

from prometheus_client import REGISTRY, start_http_server

from .collector import AccountingCollector
from .config import ExporterConfig
from .repository import PostgresRepository


def main() -> None:
    cfg = ExporterConfig.from_env()
    repo = PostgresRepository(cfg.dsn)
    collector = AccountingCollector(
        repo,
        window_seconds=cfg.window_seconds,
        hash_display_chars=cfg.hash_display_chars,
        concurrency_window_seconds=cfg.concurrency_window_seconds,
        totals_refresh_seconds=cfg.totals_refresh_seconds,
    )
    REGISTRY.register(collector)
    start_http_server(cfg.port)
    print(f"[litellm-accounting-exporter] serving :{cfg.port}/metrics (window={cfg.window_seconds}s)", flush=True)
    # One-shot startup probe: also warms the totals cache so the first scrape
    # doesn't repeat this same expensive full-table scan. Never exits — the DB
    # may simply not be up yet (litellm_accounting_up stays 0 and every failed
    # scrape logs the reason).
    try:
        collector.warm_up()
        print("[litellm-accounting-exporter] startup DB check OK", flush=True)
    except Exception as exc:
        print(
            f"[litellm-accounting-exporter] startup DB check FAILED ({type(exc).__name__}): {exc}"
            " — metrics will report litellm_accounting_up=0 until the DB is reachable",
            file=sys.stderr,
            flush=True,
        )
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:  # pragma: no cover
        pass


if __name__ == "__main__":  # pragma: no cover
    main()
