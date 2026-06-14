"""Integration test: accounting exporter SQL against a REAL seeded Postgres.

This is the only thing the unit tests can't cover — that the quoted-identifier
SQL, the SpendLogs<->VerificationToken join, and make_interval() actually work
against Postgres with LiteLLM-shaped tables.

NOT part of the default suite (tests/integration is ignored in pyproject). Run it
with the dev stack up:
    make up-dev
    .venv/bin/python -m pytest tests/integration -q
It skips cleanly if the DB (or psycopg) is unavailable.
"""

from __future__ import annotations

import os

import pytest

psycopg = pytest.importorskip("psycopg")

from fleetlm.accounting.repository import PostgresRepository  # noqa: E402

DSN = os.environ.get("TEST_LITELLM_DSN", "postgresql://litellm:litellm@localhost:5432/litellm")


@pytest.fixture(scope="module")
def repo():
    try:
        with psycopg.connect(DSN, connect_timeout=3):
            pass
    except Exception as exc:  # DB not up -> skip, don't fail
        pytest.skip(f"seeded Postgres not reachable at {DSN}: {exc}")
    return PostgresRepository(DSN)


def _by_alias(rows):
    return {(r.key_alias, r.model): r for r in rows}


def test_fetch_totals_matches_seed(repo):
    rows = repo.fetch_totals()
    idx = _by_alias(rows)
    # alpha: 260 requests on the 8b model, alias resolved from VerificationToken.
    alpha = idx[("team-alpha-app", "llama-3.1-8b-instruct")]
    assert alpha.requests == 260
    assert alpha.team == "alpha"
    assert alpha.prompt_tokens == 260 * 110
    # beta: 90 requests on the 70b model.
    assert idx[("team-beta-batch", "llama-3.1-70b-instruct")].requests == 90
    # gamma: no alias in VerificationToken -> empty key_alias (exporter will hash it).
    gamma = next(r for r in rows if r.team == "gamma")
    assert gamma.key_alias == ""
    assert gamma.requests == 50


def test_fetch_window_is_subset(repo):
    total = sum(r.requests for r in repo.fetch_totals())
    windowed = sum(r.requests for r in repo.fetch_window(300))
    assert 0 < windowed <= total


def test_collector_end_to_end_against_real_db(repo):
    """The FULL path — PostgresRepository -> AccountingCollector -> exposition —
    against real Postgres. This is as close to prod as we can get without LiteLLM
    itself: it proves the quoted-identifier SQL, the join, make_interval, and the
    anonymisation all hold against PostgreSQL's actual behaviour."""
    from prometheus_client import CollectorRegistry, generate_latest

    from fleetlm.accounting.collector import AccountingCollector

    reg = CollectorRegistry()
    reg.register(AccountingCollector(repo, window_seconds=300, hash_display_chars=12))
    text = generate_latest(reg).decode()

    # DB read succeeded.
    assert reg.get_sample_value("litellm_accounting_up", {}) == 1

    # alpha: alias resolved from VerificationToken, totals aggregated correctly.
    alpha = {"key_alias": "team-alpha-app", "team": "alpha", "model": "llama-3.1-8b-instruct"}
    assert reg.get_sample_value("litellm_requests_total", alpha) == 260
    assert reg.get_sample_value("litellm_prompt_tokens_total", alpha) == 260 * 110
    assert reg.get_sample_value("litellm_completion_tokens_total", alpha) == 260 * 210

    # gamma: no alias upstream -> truncated-hash label, never an empty/raw key.
    gamma = {"key_alias": "key-hk-gamma", "team": "gamma", "model": "qwen2.5-7b-instruct"}
    assert reg.get_sample_value("litellm_requests_total", gamma) == 50

    # KVKK: the high-cardinality PII column must not surface, even from real rows.
    assert "end_user" not in text
    assert "enduser-" not in text  # an actual end_user value from the seed

    # Window metric present and bounded by totals.
    win = reg.get_sample_value("litellm_requests_window", alpha)
    assert win is not None and 0 < win <= 260
