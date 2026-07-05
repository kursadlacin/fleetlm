"""Conformance: our capacity/fullness rules vs the FROZEN llm-d reference.

prometheus/rules/capacity.yml claims its core is a faithful copy of llm-d's
utilization saturation detector. This proves it offline, every `make validate`:
the thresholds, the admission cut, the pool-mean rule, and the stale-is-full
fallback in the rule file must match tests/conformance/reference/llmd_scheduler.yaml
exactly — so "our fullness means what llm-d's fullness means" is a tested fact,
not a comment. Also checks the mock scenarios land on the right side of the
admit cut, so `make up-dev` demonstrates the signal it claims.
"""

from __future__ import annotations

import os
import re

import pytest
import yaml

from fleetlm.config import load_metrics_map
from fleetlm.mocks.vllm.scenario import load_scenario

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
_REFERENCE = os.path.join(_HERE, "reference", "llmd_scheduler.yaml")
_CAPACITY = os.path.join(_ROOT, "prometheus", "rules", "capacity.yml")


@pytest.fixture(scope="module")
def reference():
    with open(_REFERENCE, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


@pytest.fixture(scope="module")
def capacity_rules():
    """record-name -> expr for every rule in capacity.yml."""
    with open(_CAPACITY, "r", encoding="utf-8") as fh:
        doc = yaml.safe_load(fh)
    return {
        rule["record"]: rule["expr"]
        for group in doc.get("groups", [])
        for rule in group.get("rules", [])
        if "record" in rule
    }


def _all_floats(pattern, text, what):
    found = re.findall(pattern, text)
    assert found, f"could not parse {what} from capacity.yml (rule structure changed?)"
    return [float(v) for v in found]


def test_fullness_thresholds_match_llmd(reference, capacity_rules):
    """Every waiting/kv divisor in the PodScore rule must be llm-d's default."""
    expr = capacity_rules["vllm_instance:fullness:ratio"]
    for value in _all_floats(r"requests_waiting:max\s*/\s*([\d.]+)", expr, "queue threshold"):
        assert value == reference["defaults"]["queue_depth_threshold"], (
            f"queue divisor {value} != llm-d QueueDepthThreshold "
            f"{reference['defaults']['queue_depth_threshold']}"
        )
    for value in _all_floats(r"kv_cache_usage:ratio\s*/\s*([\d.]+)", expr, "kv threshold"):
        assert value == reference["defaults"]["kv_util_threshold"], (
            f"kv divisor {value} != llm-d KVCacheUtilThreshold "
            f"{reference['defaults']['kv_util_threshold']}"
        )


def test_admission_cut_matches_llmd(reference, capacity_rules):
    expr = capacity_rules["capacity:admit"]
    (cut,) = _all_floats(r"fullness:ratio\s*<\s*bool\s*([\d.]+)", expr, "admission cut")
    assert cut == reference["defaults"]["admission_cut"]


def test_pool_saturation_is_the_mean_over_instances(reference, capacity_rules):
    """llm-d's pool Saturation is the arithmetic MEAN of pod scores — the model-
    level rule must be avg (not max/min, which would change fallback behavior)."""
    assert "pool_saturation" in reference["formula"]
    expr = capacity_rules["model:fullness:avg"]
    assert re.search(r"avg by \(model\)\s*\(vllm_instance:fullness:ratio\)", expr), (
        "model:fullness:avg must be the plain mean of instance fullness"
    )


def test_stale_instance_answers_full_not_no_data(reference, capacity_rules):
    """llm-d scores an unobservable endpoint as fully saturated. Our equivalent:
    capacity:admit must carry an `or`-fallback on up{job="vllm"} so a down/stale
    instance still answers 0 (never an absent series a consumer could misread)."""
    assert reference["defaults"]["stale_is_full"] is True
    expr = capacity_rules["capacity:admit"]
    assert re.search(
        r"or\s*\(\s*max by \(vllm_instance, model\) \(up\{job=\"vllm\"\}\) \* 0\s*\)",
        expr,
    ), "capacity:admit lost its stale-is-full fallback branch"


def test_we_scrape_what_llmd_scrapes(reference, config_dir):
    """The three signals the fullness math consumes must map to exactly the
    metric names llm-d reads (a rename would silently zero the copy), and the
    cache-config info metric llm-d also reads must be collected. LoRA info is
    deliberately deferred (documented in the reference) — not asserted."""
    mm = load_metrics_map(str(config_dir / "metrics_map.yml"))
    upstream = reference["scraped_metrics"]
    for role in ("requests_waiting", "requests_running", "kv_cache_usage", "cache_config_info"):
        assert mm.vllm.get(role) == upstream[role], (
            f"metrics_map role {role!r} maps to {mm.vllm.get(role)!r}; "
            f"llm-d reads {upstream[role]!r}"
        )


def _fullness(scenario, reference):
    d = reference["defaults"]
    return max(
        scenario.requests_waiting / d["queue_depth_threshold"],
        scenario.kv_cache_usage / d["kv_util_threshold"],
    )


@pytest.mark.parametrize("name", ["healthy", "idle"])
def test_relaxed_scenarios_sit_below_the_admit_cut(name, reference):
    sc = load_scenario(name)
    assert _fullness(sc, reference) < reference["defaults"]["admission_cut"], (
        f"{name}: fullness must be < 1.0 so the mock stack demonstrates admit=1"
    )


@pytest.mark.parametrize("name", ["hw_bound", "kv_bound", "config_bound"])
def test_saturated_scenarios_sit_above_the_admit_cut(name, reference):
    sc = load_scenario(name)
    assert _fullness(sc, reference) >= reference["defaults"]["admission_cut"], (
        f"{name}: fullness must be >= 1.0 so the mock stack demonstrates admit=0"
    )
