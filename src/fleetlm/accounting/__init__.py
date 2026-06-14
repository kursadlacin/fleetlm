"""LiteLLM accounting exporter.

Reads LiteLLM's Postgres READ-ONLY (LiteLLM_SpendLogs joined with
LiteLLM_VerificationToken) and exposes per {key_alias, team, model} request /
token / spend metrics for Prometheus. The LiteLLM Prometheus callback is an
Enterprise feature; this exporter deliberately uses only OSS data.

Design notes:
  * Cumulative totals are re-read from the DB on every scrape, so exporter
    restarts never reset the counters (the DB is the source of truth).
  * Real API keys are NEVER exposed — only key_alias, or a truncated hash.
  * No end_user (or other high-cardinality) labels reach the live metrics.
"""
