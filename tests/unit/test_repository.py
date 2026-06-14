"""Offline unit tests for PostgresRepository — no real database.

The real-Postgres path is covered by tests/integration (opt-in), but that leaves
the SQL string shape, the read-only guard, the window/interval predicates, and the
row->AcctRow coercion untested in the default offline gate. Here we monkeypatch
psycopg.connect with a fake connection so all of it runs deterministically.
"""

from __future__ import annotations

import pytest

from fleetlm.accounting.repository import PostgresRepository


class _FakeCursor:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows


class _FakeConn:
    """Records every execute() and returns canned rows for non-SET statements."""

    def __init__(self, rows, log):
        self._rows = rows
        self._log = log

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self._log.append((sql, params))
        if sql.strip().upper().startswith("SET"):
            return _FakeCursor([])
        return _FakeCursor(self._rows)


def _patch(monkeypatch, rows):
    """Patch psycopg.connect; return (repo, calls, connect_args)."""
    calls = []
    connect_args = {}

    def fake_connect(dsn, **kwargs):
        connect_args["dsn"] = dsn
        connect_args["kwargs"] = kwargs
        return _FakeConn(rows, calls)

    import psycopg

    monkeypatch.setattr(psycopg, "connect", fake_connect)
    return PostgresRepository("postgresql://x:y@h:5432/db"), calls, connect_args


# 10 columns now: ... spend, duration_seconds, errors.
_ACCT_ROWS = [
    ("hk-alpha", "team-alpha", "alpha", "llama-8b", 10, 1000, 2000, 0.5, 123.4, 2),
    # All-NULL row -> must coerce to safe defaults, never crash.
    (None, None, None, None, None, None, None, None, None, None),
]


def test_fetch_totals_maps_and_coerces_rows(monkeypatch):
    repo, _calls, _ = _patch(monkeypatch, _ACCT_ROWS)
    rows = repo.fetch_totals()
    assert len(rows) == 2
    a = rows[0]
    assert (a.api_key, a.key_alias, a.team, a.model) == ("hk-alpha", "team-alpha", "alpha", "llama-8b")
    assert (a.requests, a.prompt_tokens, a.completion_tokens) == (10, 1000, 2000)
    assert a.spend == pytest.approx(0.5)
    assert a.duration_seconds == pytest.approx(123.4)
    assert a.errors == 2
    z = rows[1]
    assert (z.api_key, z.key_alias, z.team, z.model) == ("", "", "", "")
    assert (z.requests, z.prompt_tokens, z.completion_tokens, z.spend, z.duration_seconds, z.errors) == (0, 0, 0, 0.0, 0.0, 0)


def test_fetch_totals_sql_shape_and_no_where(monkeypatch):
    repo, calls, _ = _patch(monkeypatch, _ACCT_ROWS)
    repo.fetch_totals()
    select = [s for s, _p in calls if "SELECT" in s.upper()][0]
    assert 'FROM "LiteLLM_SpendLogs" s' in select
    assert 'LEFT JOIN "LiteLLM_VerificationToken" v ON v."token" = s."api_key"' in select
    assert 'EXTRACT(EPOCH FROM (s."endTime" - s."startTime"))' in select  # duration
    assert 's."status"' in select  # error count
    assert "GROUP BY" in select
    assert "WHERE" not in select.upper()


def test_read_only_transaction_is_set_before_select(monkeypatch):
    repo, calls, _ = _patch(monkeypatch, _ACCT_ROWS)
    repo.fetch_totals()
    assert calls[0][0].strip().upper() == "SET TRANSACTION READ ONLY"
    assert "SELECT" in calls[1][0].upper()


def test_fetch_window_adds_time_filter_and_passes_param(monkeypatch):
    repo, calls, _ = _patch(monkeypatch, _ACCT_ROWS)
    repo.fetch_window(300)
    sql, params = [(s, p) for s, p in calls if "SELECT" in s.upper()][0]
    assert 'WHERE s."startTime" >= now() - make_interval(secs => %s)' in sql
    assert params == (300,)


def test_connect_uses_dsn_and_timeout(monkeypatch):
    repo, _calls, connect_args = _patch(monkeypatch, _ACCT_ROWS)
    repo.fetch_totals()
    assert connect_args["dsn"] == "postgresql://x:y@h:5432/db"
    assert connect_args["kwargs"].get("connect_timeout") == 5


def test_fetch_intervals_shape_filter_and_param(monkeypatch):
    # Includes a (None, x) row that must be dropped (open/missing endTime).
    rows = [(1.0, 2.0), (5.0, 7.5), (None, 9.0), (3.0, None)]
    repo, calls, _ = _patch(monkeypatch, rows)
    out = repo.fetch_intervals(600)
    assert out == [(1.0, 2.0), (5.0, 7.5)]  # None pairs filtered, floats coerced
    sql, params = [(s, p) for s, p in calls if "SELECT" in s.upper()][0]
    assert 'EXTRACT(EPOCH FROM s."startTime")' in sql
    assert 's."endTime" IS NOT NULL' in sql
    assert params == (600,)
    assert calls[0][0].strip().upper() == "SET TRANSACTION READ ONLY"
