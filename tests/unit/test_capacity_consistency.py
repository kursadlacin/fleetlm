"""Cross-file consistency for the capacity signal's fleetlm extensions.

The per-request speed promise exists in TWO places that must move together:

* prometheus/rules/slo.yml   — the TPOT SLO bucket (`le="0.05"`): the share of
  tokens meeting the promise, shown to managers.
* prometheus/rules/capacity.yml — target_tokps (= 1 / tpot_target): the divisor
  that turns the learned throughput ceiling into "how many concurrent requests
  fit while everyone keeps the promised speed".

If someone retunes one file and forgets the other, the admission gate and the
SLO panel would silently tell two different stories about the same promise —
this test makes that a hard failure. It also pins the header docs in
capacity.yml to the values its PromQL actually uses.
"""

from __future__ import annotations

import os
import re

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_SLO = os.path.join(_ROOT, "prometheus", "rules", "slo.yml")
_CAPACITY = os.path.join(_ROOT, "prometheus", "rules", "capacity.yml")


def _read(path):
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _grab(pattern, text, what, where):
    m = re.search(pattern, text)
    assert m, f"could not parse {what} from {where} (structure changed?)"
    return float(m.group(1))


@pytest.fixture(scope="module")
def slo_text():
    return _read(_SLO)


@pytest.fixture(scope="module")
def capacity_text():
    return _read(_CAPACITY)


def test_speed_target_matches_the_tpot_slo(slo_text, capacity_text):
    """target_tokps in the headroom rule must equal 1 / the TPOT SLO bucket."""
    tpot_le = _grab(
        r'inter_token_latency_seconds_bucket\{le="([\d.]+)"\}',
        slo_text,
        "TPOT SLO bucket",
        "slo.yml",
    )
    target_tokps = _grab(
        r"saturated_tokps:est\s*/\s*([\d.]+)",
        capacity_text,
        "target_tokps divisor",
        "capacity.yml",
    )
    assert target_tokps == pytest.approx(1.0 / tpot_le), (
        f"capacity.yml divides the ceiling by {target_tokps} tok/s but slo.yml "
        f"promises TPOT <= {tpot_le}s (= {1.0 / tpot_le:.0f} tok/s) — change them "
        f"TOGETHER (and check the new le is a real vLLM histogram bucket; see the "
        f"le-formatting gotcha in slo.yml)"
    )


def test_capacity_header_docs_match_the_promql(capacity_text):
    """The tuning header must state the values the expressions actually use —
    an operator retunes by reading that header."""
    header_target = _grab(
        r"target_tokps\s*=\s*([\d.]+)", capacity_text, "target_tokps header", "capacity.yml"
    )
    expr_target = _grab(
        r"saturated_tokps:est\s*/\s*([\d.]+)", capacity_text, "target divisor", "capacity.yml"
    )
    assert header_target == expr_target

    header_prefill = _grab(
        r"prefill_heavy\s*=\s*([\d.]+)", capacity_text, "prefill_heavy header", "capacity.yml"
    )
    expr_prefill = _grab(
        r"prefill_time_fraction:ratio5m\s*<\s*bool\s*([\d.]+)",
        capacity_text,
        "prefill gate",
        "capacity.yml",
    )
    assert header_prefill == expr_prefill

    header_queue = _grab(
        r"queue_depth_threshold\s*=\s*([\d.]+)", capacity_text, "queue header", "capacity.yml"
    )
    header_kv = _grab(
        r"kv_util_threshold\s*=\s*([\d.]+)", capacity_text, "kv header", "capacity.yml"
    )
    for value in re.findall(r"requests_waiting:max\s*/\s*([\d.]+)", capacity_text):
        assert float(value) == header_queue
    for value in re.findall(r"kv_cache_usage:ratio\s*/\s*([\d.]+)", capacity_text):
        assert float(value) == header_kv
