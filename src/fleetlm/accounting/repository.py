"""Data access for the accounting exporter.

A small Repository interface sits in front of the DB so the collector can be unit
tested with an in-memory fake (no Postgres, deterministic). The Postgres
implementation issues read-only aggregate SELECTs against LiteLLM's OSS tables.

Required columns (quoted CamelCase, as LiteLLM creates them):
  LiteLLM_SpendLogs:        "api_key", "team_id", "model", "prompt_tokens",
                            "completion_tokens", "spend", "startTime", "endTime",
                            "status"
  LiteLLM_VerificationToken:"token" (= hashed api_key), "key_alias"
If your LiteLLM version names a column differently, adjust the SQL below — it is
the single place that touches the schema.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Tuple

try:  # typing only; runtime fallback keeps imports light for unit tests
    from typing import Protocol
except ImportError:  # pragma: no cover
    Protocol = object  # type: ignore


@dataclass(frozen=True)
class AcctRow:
    """One aggregated accounting row, grouped by (api_key, team, model)."""

    api_key: str
    key_alias: str
    team: str
    model: str
    requests: int
    prompt_tokens: int
    completion_tokens: int
    spend: float
    duration_seconds: float = 0.0  # SUM(endTime - startTime); avg = /requests
    errors: int = 0  # COUNT(status <> 'success')


class Repository(Protocol):
    def fetch_totals(self) -> List[AcctRow]:
        """Cumulative totals over all time (counters; restart-safe)."""
        ...

    def fetch_window(self, seconds: int) -> List[AcctRow]:
        """Totals over the last `seconds` (recent-activity gauges)."""
        ...

    def fetch_intervals(self, seconds: int) -> List[Tuple[float, float]]:
        """(start_epoch, end_epoch) per request in the last `seconds`, for the
        peak-concurrency (max parallel requests) computation."""
        ...


_BASE_SQL = """
SELECT s."api_key" AS api_key,
       COALESCE(v."key_alias", '') AS key_alias,
       COALESCE(s."team_id", '') AS team,
       COALESCE(s."model", '') AS model,
       COUNT(*) AS requests,
       COALESCE(SUM(s."prompt_tokens"), 0) AS prompt_tokens,
       COALESCE(SUM(s."completion_tokens"), 0) AS completion_tokens,
       COALESCE(SUM(s."spend"), 0) AS spend,
       COALESCE(SUM(EXTRACT(EPOCH FROM (s."endTime" - s."startTime"))), 0) AS duration_seconds,
       COALESCE(SUM(CASE WHEN s."status" IS NOT NULL AND s."status" <> 'success' THEN 1 ELSE 0 END), 0) AS errors
FROM "LiteLLM_SpendLogs" s
LEFT JOIN "LiteLLM_VerificationToken" v ON v."token" = s."api_key"
{where}
GROUP BY s."api_key", v."key_alias", s."team_id", s."model"
"""

_INTERVALS_SQL = """
SELECT EXTRACT(EPOCH FROM s."startTime"), EXTRACT(EPOCH FROM s."endTime")
FROM "LiteLLM_SpendLogs" s
WHERE s."startTime" >= now() - make_interval(secs => %s) AND s."endTime" IS NOT NULL
"""


class PostgresRepository:
    """Reads LiteLLM's Postgres. Connects per call so DB restarts can't leave a
    stale connection wedged. The DB user must be READ-ONLY (see README)."""

    def __init__(self, dsn: str):
        self._dsn = dsn

    def _run(self, where: str, params) -> List[AcctRow]:
        import psycopg  # lazy: not needed for unit tests / mocks

        sql = _BASE_SQL.format(where=where)
        with psycopg.connect(self._dsn, connect_timeout=5) as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            cur = conn.execute(sql, params)
            rows = cur.fetchall()
        out = []
        for r in rows:
            out.append(
                AcctRow(
                    api_key=str(r[0] or ""),
                    key_alias=str(r[1] or ""),
                    team=str(r[2] or ""),
                    model=str(r[3] or ""),
                    requests=int(r[4] or 0),
                    prompt_tokens=int(r[5] or 0),
                    completion_tokens=int(r[6] or 0),
                    spend=float(r[7] or 0.0),
                    duration_seconds=float(r[8] or 0.0),
                    errors=int(r[9] or 0),
                )
            )
        return out

    def fetch_totals(self) -> List[AcctRow]:
        return self._run(where="", params=None)

    def fetch_window(self, seconds: int) -> List[AcctRow]:
        return self._run(
            where='WHERE s."startTime" >= now() - make_interval(secs => %s)',
            params=(int(seconds),),
        )

    def fetch_intervals(self, seconds: int) -> List[Tuple[float, float]]:
        import psycopg  # lazy

        with psycopg.connect(self._dsn, connect_timeout=5) as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            rows = conn.execute(_INTERVALS_SQL, (int(seconds),)).fetchall()
        return [(float(a), float(b)) for a, b in rows if a is not None and b is not None]
