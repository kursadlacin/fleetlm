"""Integration test: the dashboard's max/mean-parallel SQL vs the Python
reference, against the seeded Postgres. Proves the sweep-line SQL agrees with
collector.peak_concurrency on PostgreSQL's actual ordering/window semantics.

Not in the default suite (tests/integration is ignored). Run with the dev
postgres up (`make up-dev` or just the postgres service); skips if unreachable.
"""

from __future__ import annotations

import os

import pytest

psycopg = pytest.importorskip("psycopg")

from fleetlm.accounting.collector import peak_concurrency  # noqa: E402

DSN = os.environ.get("TEST_LITELLM_DSN", "postgresql://litellm:litellm@localhost:5432/litellm")

_MAXPAR_SQL = """
WITH f AS (
  SELECT s."startTime" AS st, s."endTime" AS en
  FROM "LiteLLM_SpendLogs" s
  LEFT JOIN "LiteLLM_VerificationToken" v ON v."token" = s."api_key"
  WHERE v."key_alias" = %s AND s."endTime" IS NOT NULL
),
ev AS (SELECT st AS t, 1 AS d FROM f UNION ALL SELECT en AS t, -1 AS d FROM f)
SELECT
  (SELECT COALESCE(max(running),0) FROM (SELECT sum(d) OVER (ORDER BY t, d) AS running FROM ev) z) AS max_parallel,
  (SELECT COALESCE(sum(EXTRACT(EPOCH FROM (en-st))),0) FROM f) AS total_busy,
  (SELECT EXTRACT(EPOCH FROM (max(en)-min(st))) FROM f) AS span
"""

_INTERVALS_SQL = """
SELECT EXTRACT(EPOCH FROM s."startTime"), EXTRACT(EPOCH FROM s."endTime")
FROM "LiteLLM_SpendLogs" s
LEFT JOIN "LiteLLM_VerificationToken" v ON v."token" = s."api_key"
WHERE v."key_alias" = %s AND s."endTime" IS NOT NULL
"""


@pytest.fixture(scope="module")
def conn():
    try:
        c = psycopg.connect(DSN, connect_timeout=3)
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"seeded Postgres not reachable at {DSN}: {exc}")
    yield c
    c.close()


def test_sql_max_parallel_matches_python(conn):
    key = "team-alpha-app"
    sql_max, total_busy, span = conn.execute(_MAXPAR_SQL, (key,)).fetchone()
    intervals = [(float(a), float(b)) for a, b in conn.execute(_INTERVALS_SQL, (key,)).fetchall()]

    assert intervals, "seed produced no alpha intervals"
    py_peak = peak_concurrency(intervals)
    assert int(sql_max) == py_peak, f"SQL max_parallel {sql_max} != python peak {py_peak}"

    # Mean parallel (Little's law) is positive and sane.
    mean = float(total_busy) / float(span) if span else 0.0
    assert mean > 0
