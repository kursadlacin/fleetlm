"""Prometheus custom collector for LiteLLM accounting.

Cumulative totals are read from the DB (so exporter restarts never reset
counters) and cached for totals_refresh_seconds — re-scanning the whole
SpendLogs table every 15s scrape doesn't scale once it has tens of millions of
rows. Each scrape also reads a recent-window view (always fresh, already
bounded by time), anonymises keys, aggregates to the low-cardinality
{key_alias, team, model} label set, and emits:

  litellm_accounting_up                 1 if the DB read succeeded, else 0
  litellm_requests_total                cumulative requests
  litellm_errors_total                  cumulative failed requests (status <> 'success')
  litellm_prompt_tokens_total           cumulative prompt tokens
  litellm_completion_tokens_total       cumulative completion tokens
  litellm_spend_usd_total               cumulative spend (USD)
  litellm_request_duration_seconds      cumulative request latency (summary: _sum/_count)
  litellm_requests_window               requests in the last window_seconds
  litellm_tokens_window                 total tokens in the last window_seconds
  litellm_concurrent_requests_peak      max requests in flight at once over the
                                        last concurrency_window_seconds (machine-level)

No raw API key and no end_user label ever appears.
"""

from __future__ import annotations

import sys
import time
from collections import defaultdict
from typing import Dict, List, Optional, Tuple

from prometheus_client.core import (
    CounterMetricFamily,
    GaugeMetricFamily,
    SummaryMetricFamily,
)

from .anonymize import display_key
from .repository import AcctRow, Repository

_LABELS = ["key_alias", "team", "model"]
Key = Tuple[str, str, str]

# Exposed metric names. The dashboard catalog test strips _sum/_count, so the
# duration summary is listed by its base name.
EXPORTER_METRIC_NAMES = (
    "litellm_accounting_up",
    "litellm_requests_total",
    "litellm_errors_total",
    "litellm_prompt_tokens_total",
    "litellm_completion_tokens_total",
    "litellm_spend_usd_total",
    "litellm_request_duration_seconds",
    "litellm_requests_window",
    "litellm_tokens_window",
    "litellm_concurrent_requests_peak",
)


def peak_concurrency(intervals: List[Tuple[float, float]]) -> int:
    """Max number of requests in flight at the same instant.

    Sweep line over interval endpoints — robust to scrape timing (it uses the
    real start/end timestamps, not a sampled gauge). At equal timestamps an end
    is processed before a start, so back-to-back requests don't count as
    overlapping.
    """
    events: List[Tuple[float, int]] = []
    for start, end in intervals:
        if end < start:
            end = start
        events.append((start, 1))
        events.append((end, -1))
    events.sort(key=lambda x: (x[0], x[1]))
    cur = peak = 0
    for _, delta in events:
        cur += delta
        if cur > peak:
            peak = cur
    return peak


class _Acc:
    __slots__ = ("requests", "prompt_tokens", "completion_tokens", "spend", "duration_seconds", "errors")

    def __init__(self):
        self.requests = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.spend = 0.0
        self.duration_seconds = 0.0
        self.errors = 0


class AccountingCollector:
    def __init__(
        self,
        repo: Repository,
        window_seconds: int = 300,
        hash_display_chars: int = 12,
        concurrency_window_seconds: int = 60,
        totals_refresh_seconds: int = 300,
        now_fn=time.monotonic,
    ):
        self._repo = repo
        self._window = window_seconds
        self._chars = hash_display_chars
        self._cwindow = concurrency_window_seconds
        # fetch_totals() is an unbounded GROUP BY over ALL of LiteLLM_SpendLogs
        # (needed so counters survive an exporter restart). At real fleet scale
        # (tens of millions of rows) re-running that full scan on every 15s
        # Prometheus scrape hammers the live LiteLLM DB. Cache it and only
        # re-scan every totals_refresh_seconds; the window/interval gauges
        # already give sub-minute freshness for recent activity.
        self._totals_refresh = totals_refresh_seconds
        self._now = now_fn
        self._totals_cache: List[AcctRow] = []
        self._totals_cache_at: Optional[float] = None

    def warm_up(self) -> None:
        """Force the initial totals fetch so startup surfaces DB errors
        immediately, instead of leaving the first scrape to discover them."""
        self._get_totals()

    def _get_totals(self) -> List[AcctRow]:
        now = self._now()
        if self._totals_cache_at is None or (now - self._totals_cache_at) >= self._totals_refresh:
            self._totals_cache = self._repo.fetch_totals()
            self._totals_cache_at = now
        return self._totals_cache

    def _aggregate(self, rows: List[AcctRow]) -> Dict[Key, _Acc]:
        """Collapse raw rows onto the anonymised {key_alias, team, model} key."""
        out: Dict[Key, _Acc] = defaultdict(_Acc)
        for r in rows:
            alias = display_key(r.api_key, r.key_alias, self._chars)
            acc = out[(alias, r.team, r.model)]
            acc.requests += r.requests
            acc.prompt_tokens += r.prompt_tokens
            acc.completion_tokens += r.completion_tokens
            acc.spend += r.spend
            acc.duration_seconds += r.duration_seconds
            acc.errors += r.errors
        return out

    def collect(self):
        try:
            totals = self._get_totals()
            window = self._repo.fetch_window(self._window)
            intervals = (
                self._repo.fetch_intervals(self._cwindow)
                if hasattr(self._repo, "fetch_intervals")
                else []
            )
            up = 1
        except Exception as exc:  # DB unavailable -> report down, don't crash the scrape
            totals, window, intervals, up = [], [], [], 0
            # The operator's only path to the root cause on an air-gapped box is
            # this container's log — name the real error, never swallow it.
            print(
                f"[litellm-accounting-exporter] DB read failed ({type(exc).__name__}): {exc}"
                ' — check LITELLM_DB_DSN (host/user/password/sslmode) and SELECT grants on'
                ' "LiteLLM_SpendLogs"/"LiteLLM_VerificationToken"',
                file=sys.stderr,
                flush=True,
            )

        yield GaugeMetricFamily(
            "litellm_accounting_up", "1 if the LiteLLM DB read succeeded", value=up
        )
        if up == 0:
            return

        req = CounterMetricFamily("litellm_requests", "Total LiteLLM requests", labels=_LABELS)
        err = CounterMetricFamily("litellm_errors", "Total failed requests (status <> 'success')", labels=_LABELS)
        ptok = CounterMetricFamily("litellm_prompt_tokens", "Total prompt tokens", labels=_LABELS)
        ctok = CounterMetricFamily("litellm_completion_tokens", "Total completion tokens", labels=_LABELS)
        spend = CounterMetricFamily("litellm_spend_usd", "Total spend (USD)", labels=_LABELS)
        dur = SummaryMetricFamily(
            "litellm_request_duration_seconds", "Request latency (proxy-measured)", labels=_LABELS
        )
        for (alias, team, model), a in self._aggregate(totals).items():
            lv = [alias, team, model]
            req.add_metric(lv, a.requests)
            err.add_metric(lv, a.errors)
            ptok.add_metric(lv, a.prompt_tokens)
            ctok.add_metric(lv, a.completion_tokens)
            spend.add_metric(lv, a.spend)
            dur.add_metric(lv, count_value=a.requests, sum_value=a.duration_seconds)
        yield req
        yield err
        yield ptok
        yield ctok
        yield spend
        yield dur

        wreq = GaugeMetricFamily(
            "litellm_requests_window", f"Requests in the last {self._window}s", labels=_LABELS
        )
        wtok = GaugeMetricFamily(
            "litellm_tokens_window", f"Tokens in the last {self._window}s", labels=_LABELS
        )
        for (alias, team, model), a in self._aggregate(window).items():
            lv = [alias, team, model]
            wreq.add_metric(lv, a.requests)
            wtok.add_metric(lv, a.prompt_tokens + a.completion_tokens)
        yield wreq
        yield wtok

        # Machine-level peak parallelism over the recent concurrency window.
        yield GaugeMetricFamily(
            "litellm_concurrent_requests_peak",
            f"Max requests in flight at once over the last {self._cwindow}s",
            value=peak_concurrency(intervals),
        )
