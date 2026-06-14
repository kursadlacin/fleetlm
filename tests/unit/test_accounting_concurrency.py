"""Unit tests for the new latency + peak-concurrency metrics.

peak_concurrency is the core of the "max parallel requests" answer, so it gets
direct sweep-line coverage; the collector test proves the metrics surface with
the right values from a fake repo (no DB).
"""

from __future__ import annotations

from prometheus_client import CollectorRegistry

from fleetlm.accounting.collector import AccountingCollector, peak_concurrency
from fleetlm.accounting.repository import AcctRow


def test_peak_concurrency_basic_cases():
    assert peak_concurrency([]) == 0
    # Non-overlapping -> never more than 1 at once.
    assert peak_concurrency([(0, 1), (1, 2), (2, 3)]) == 1
    # All overlap -> N.
    assert peak_concurrency([(0, 10), (1, 9), (2, 8), (3, 7)]) == 4
    # Two overlap, a third disjoint -> peak 2.
    assert peak_concurrency([(0, 5), (1, 6), (10, 11)]) == 2


def test_peak_concurrency_touching_intervals_do_not_overlap():
    # end == start: back-to-back, not simultaneous.
    assert peak_concurrency([(0, 1), (1, 2)]) == 1


def test_peak_concurrency_reversed_interval_is_clamped():
    # Clock skew: end before start. Clamped to zero-length, must not inflate the
    # count or crash. One reversed interval alone -> 0; with a real one -> 1.
    assert peak_concurrency([(5, 3)]) == 0
    assert peak_concurrency([(5, 3), (0, 10)]) == 1


def test_peak_concurrency_phased_load():
    # 2 concurrent early, then a burst of 5 later -> peak 5.
    early = [(0, 2), (0.5, 2.5)]
    burst = [(10, 12), (10, 12), (10, 12), (10, 12), (10, 12)]
    assert peak_concurrency(early + burst) == 5


class FakeRepo:
    def __init__(self, rows, intervals):
        self._rows = rows
        self._intervals = intervals

    def fetch_totals(self):
        return self._rows

    def fetch_window(self, seconds):
        return self._rows

    def fetch_intervals(self, seconds):
        return self._intervals


def test_collector_emits_latency_and_concurrency():
    rows = [
        # 10 requests on m, 25s total duration -> avg 2.5s.
        AcctRow("sk-a", "team-x", "x", "m", 10, 1000, 2000, 0.5, duration_seconds=25.0),
    ]
    intervals = [(0, 3), (1, 4), (1, 4), (2, 5)]  # peak 4 around t=2
    reg = CollectorRegistry()
    reg.register(AccountingCollector(FakeRepo(rows, intervals)))

    labels = {"key_alias": "team-x", "team": "x", "model": "m"}
    assert reg.get_sample_value("litellm_request_duration_seconds_count", labels) == 10
    assert reg.get_sample_value("litellm_request_duration_seconds_sum", labels) == 25.0
    # avg = sum/count = 2.5s
    assert reg.get_sample_value("litellm_concurrent_requests_peak", {}) == 4


def test_concurrency_zero_without_intervals_support():
    # A repo lacking fetch_intervals must not break the scrape (peak -> 0).
    class MinimalRepo:
        def fetch_totals(self):
            return [AcctRow("sk-a", "al", "t", "m", 1, 1, 1, 0.0)]

        def fetch_window(self, seconds):
            return self.fetch_totals()

    reg = CollectorRegistry()
    reg.register(AccountingCollector(MinimalRepo()))
    assert reg.get_sample_value("litellm_concurrent_requests_peak", {}) == 0
    assert reg.get_sample_value("litellm_accounting_up", {}) == 1
