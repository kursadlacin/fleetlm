"""Unit tests for the accounting exporter — collector + anonymisation.

Run with an in-memory fake repository: no Postgres, deterministic, fast. These
guard the security/KVKK requirement (no raw key / no PII leaks) and the
restart-safe cumulative-counter behaviour.
"""

from __future__ import annotations

import pytest
from prometheus_client import CollectorRegistry, generate_latest

from fleetlm.accounting.anonymize import display_key
from fleetlm.accounting.collector import AccountingCollector
from fleetlm.accounting.config import ExporterConfig
from fleetlm.accounting.repository import AcctRow


class FakeRepo:
    def __init__(self, totals, window=None, fail=False):
        self._t = totals
        self._w = totals if window is None else window
        self._fail = fail

    def fetch_totals(self):
        if self._fail:
            raise RuntimeError("db down")
        return self._t

    def fetch_window(self, seconds):
        if self._fail:
            raise RuntimeError("db down")
        return self._w


ROWS = [
    AcctRow("sk-abcdef1234567890", "team-alpha", "alpha", "llama-8b", 10, 1000, 2000, 0.5),
    AcctRow("sk-zzzzzz999", "", "beta", "llama-8b", 5, 500, 700, 0.2),
    # Same alias/team/model as row 0 -> must aggregate.
    AcctRow("sk-rotatedkey", "team-alpha", "alpha", "llama-8b", 3, 300, 100, 0.1),
]


def _registry(repo):
    reg = CollectorRegistry()
    reg.register(AccountingCollector(repo, window_seconds=300, hash_display_chars=12))
    return reg


def test_cumulative_counters_aggregate_by_alias():
    reg = _registry(FakeRepo(ROWS))
    labels = {"key_alias": "team-alpha", "team": "alpha", "model": "llama-8b"}
    assert reg.get_sample_value("litellm_requests_total", labels) == 13
    assert reg.get_sample_value("litellm_prompt_tokens_total", labels) == 1300
    assert reg.get_sample_value("litellm_completion_tokens_total", labels) == 2100
    assert reg.get_sample_value("litellm_spend_usd_total", labels) == pytest.approx(0.6)


def test_missing_alias_falls_back_to_truncated_hash_not_raw_key():
    reg = _registry(FakeRepo(ROWS))
    text = generate_latest(reg).decode()
    # Beta consumer had no alias -> shown as a truncated hash, never the raw key.
    assert reg.get_sample_value(
        "litellm_requests_total", {"key_alias": "key-zzzzzz999", "team": "beta", "model": "llama-8b"}
    ) == 5
    assert "sk-zzzzzz999" not in text
    assert "sk-abcdef1234567890" not in text
    assert "sk-rotatedkey" not in text


def test_no_high_cardinality_or_pii_labels():
    text = generate_latest(_registry(FakeRepo(ROWS))).decode()
    # None of LiteLLM's PII / high-cardinality columns may surface as a label.
    for forbidden in ("end_user", "requester_ip_address", "api_key"):
        assert forbidden not in text, f"{forbidden} must never appear in metrics"


def test_window_gauges_present():
    reg = _registry(FakeRepo(ROWS))
    labels = {"key_alias": "team-alpha", "team": "alpha", "model": "llama-8b"}
    assert reg.get_sample_value("litellm_requests_window", labels) == 13
    assert reg.get_sample_value("litellm_tokens_window", labels) == 3400  # prompt+completion


def test_db_down_reports_up_zero_and_no_counters():
    reg = _registry(FakeRepo(ROWS, fail=True))
    assert reg.get_sample_value("litellm_accounting_up", {}) == 0
    assert reg.get_sample_value(
        "litellm_requests_total", {"key_alias": "team-alpha", "team": "alpha", "model": "llama-8b"}
    ) is None


def test_up_one_when_healthy():
    reg = _registry(FakeRepo(ROWS))
    assert reg.get_sample_value("litellm_accounting_up", {}) == 1


def test_db_failure_logs_the_real_error(capsys):
    """up=0 alone is undiagnosable on an air-gapped box — the collector must name
    the underlying exception in the container log (stderr), not swallow it."""
    reg = _registry(FakeRepo(ROWS, fail=True))
    assert reg.get_sample_value("litellm_accounting_up", {}) == 0
    err = capsys.readouterr().err
    assert "DB read failed" in err
    assert "RuntimeError" in err and "db down" in err


@pytest.mark.parametrize(
    "api_key,alias,expected",
    [
        ("sk-deadbeef0000", "prod-team", "prod-team"),     # alias wins
        ("sk-deadbeef0000", "", "key-deadbeef0000"),       # sk- stripped, truncated
        ("hashedvalue123456789", "", "key-hashedvalue1"),   # no sk- prefix, 12 chars
        ("", "", "unknown"),                                # nothing -> unknown
    ],
)
def test_display_key(api_key, alias, expected):
    assert display_key(api_key, alias, hash_display_chars=12) == expected


def test_real_world_model_and_team_shapes_pass_through_unmangled():
    """Live LiteLLM writes `model` as a provider-prefixed string (e.g.
    "hosted_vllm/llama-3.1-8b") and `team_id` as a UUID. The exporter groups by
    them verbatim — it must not split, trim, or otherwise mangle these values."""
    model = "hosted_vllm/llama-3.1-8b-instruct"
    team = "a1b2c3d4-5e6f-7081-92a3-b4c5d6e7f809"
    rows = [AcctRow("sk-live", "live-key", team, model, 7, 70, 140, 0.07)]
    reg = _registry(FakeRepo(rows))
    labels = {"key_alias": "live-key", "team": team, "model": model}
    assert reg.get_sample_value("litellm_requests_total", labels) == 7
    # The slash and UUID survive into the exposition text exactly.
    text = generate_latest(reg).decode()
    assert model in text and team in text


def test_config_requires_dsn():
    with pytest.raises(ValueError):
        ExporterConfig.from_env(env={})
    cfg = ExporterConfig.from_env(env={"LITELLM_DB_DSN": "postgresql://x", "ACCT_EXPORTER_PORT": "9200"})
    assert cfg.port == 9200
