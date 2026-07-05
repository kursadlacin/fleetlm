"""Exporter configuration, sourced entirely from environment (see
config/exporter.env.example). Nothing here is hardcoded for an environment."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class ExporterConfig:
    dsn: str
    window_seconds: int = 300
    port: int = 9105
    hash_display_chars: int = 12
    concurrency_window_seconds: int = 60
    totals_refresh_seconds: int = 300

    @staticmethod
    def from_env(env=None) -> "ExporterConfig":
        env = env if env is not None else os.environ
        dsn = env.get("LITELLM_DB_DSN", "")
        if not dsn:
            raise ValueError(
                "LITELLM_DB_DSN is required (read-only DSN to LiteLLM's Postgres). "
                "See config/exporter.env.example."
            )
        return ExporterConfig(
            dsn=dsn,
            window_seconds=int(env.get("ACCT_WINDOW_SECONDS", "300")),
            port=int(env.get("ACCT_EXPORTER_PORT", "9105")),
            hash_display_chars=int(env.get("ACCT_HASH_DISPLAY_CHARS", "12")),
            concurrency_window_seconds=int(env.get("ACCT_CONCURRENCY_WINDOW_SECONDS", "60")),
            totals_refresh_seconds=int(env.get("ACCT_TOTALS_REFRESH_SECONDS", "300")),
        )
