"""Unit test for the LiteLLM error metric (litellm_errors_total)."""

from __future__ import annotations

from prometheus_client import CollectorRegistry

from fleetlm.accounting.collector import AccountingCollector
from fleetlm.accounting.repository import AcctRow


class FakeRepo:
    def __init__(self, rows):
        self._rows = rows

    def fetch_totals(self):
        return self._rows

    def fetch_window(self, seconds):
        return self._rows

    def fetch_intervals(self, seconds):
        return []


def test_errors_total_emitted_and_aggregated():
    rows = [
        AcctRow("sk-a", "alias", "t", "m", 100, 1000, 2000, 0.5, duration_seconds=10.0, errors=7),
        # second key resolving to the SAME alias -> errors must add up.
        AcctRow("sk-b", "alias", "t", "m", 50, 500, 1000, 0.2, duration_seconds=5.0, errors=3),
    ]
    reg = CollectorRegistry()
    reg.register(AccountingCollector(FakeRepo(rows)))
    labels = {"key_alias": "alias", "team": "t", "model": "m"}
    assert reg.get_sample_value("litellm_errors_total", labels) == 10
    assert reg.get_sample_value("litellm_requests_total", labels) == 150


def test_errors_default_zero_when_unset():
    # An AcctRow without errors (older callers) -> 0, no crash.
    rows = [AcctRow("sk-a", "alias", "t", "m", 5, 5, 5, 0.0)]
    reg = CollectorRegistry()
    reg.register(AccountingCollector(FakeRepo(rows)))
    assert reg.get_sample_value(
        "litellm_errors_total", {"key_alias": "alias", "team": "t", "model": "m"}
    ) == 0
