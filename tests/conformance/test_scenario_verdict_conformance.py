"""Conformance: the mock SCENARIOS must match the bottleneck truth table.

The promtool tests (tests/rules/bottleneck_test.yaml) prove the RULE classifies
synthetic signals correctly. This proves the other half: that each named mock
scenario actually carries gauge levels that land in the region its description
promises — so `make up-dev` demonstrates the verdict it claims, and a scenario
edit that quietly breaks the demo is caught.

Thresholds are parsed straight from prometheus/rules/bottleneck.yml, so this test
can never drift from the rule it is checking against.
"""

from __future__ import annotations

import os
import re

import pytest

from fleetlm.config.loader import load_gpu_pinning
from fleetlm.mocks.dcgm.scenario import load_dcgm_scenario
from fleetlm.mocks.vllm.scenario import load_scenario

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_BOTTLENECK = os.path.join(_ROOT, "prometheus", "rules", "bottleneck.yml")


@pytest.fixture(scope="module")
def thresholds():
    """Parse queue_warn / kv_high / tensor_high from the live rule expressions."""
    with open(_BOTTLENECK, "r", encoding="utf-8") as fh:
        text = fh.read()

    def grab(pattern, what):
        m = re.search(pattern, text)
        assert m, f"could not parse {what} from bottleneck.yml (rule structure changed?)"
        return float(m.group(1))

    return {
        "queue_warn": grab(r"requests_waiting:max\s*>\s*bool\s*([\d.]+)", "queue_warn"),
        "kv_high": grab(r"kv_cache_usage:ratio\s*>=\s*bool\s*([\d.]+)", "kv_high"),
        "tensor_high": grab(r"gpu_tensor_active:max\s*>=\s*bool\s*([\d.]+)", "tensor_high"),
    }


@pytest.mark.parametrize("name", ["healthy", "idle"])
def test_healthy_scenarios_have_empty_queue(name, thresholds):
    sc = load_scenario(name)
    assert sc.requests_waiting <= thresholds["queue_warn"], (
        f"{name}: waiting={sc.requests_waiting} should be <= queue_warn "
        f"{thresholds['queue_warn']} (else it would not read as Healthy)"
    )


def test_config_bound_is_queued_but_kv_low(thresholds):
    sc = load_scenario("config_bound")
    assert sc.requests_waiting > thresholds["queue_warn"], "config_bound must have a queue"
    assert sc.kv_cache_usage < thresholds["kv_high"], (
        "config_bound KV must be BELOW kv_high, else it would misread as HW/KV-bound"
    )


@pytest.mark.parametrize("name", ["hw_bound", "kv_bound"])
def test_saturated_scenarios_are_queued_with_kv_full(name, thresholds):
    """Both HW- and KV-bound share the queue+KV-full branch; tensor splits them."""
    sc = load_scenario(name)
    assert sc.requests_waiting > thresholds["queue_warn"], f"{name} must have a queue"
    assert sc.kv_cache_usage >= thresholds["kv_high"], (
        f"{name}: kv={sc.kv_cache_usage} must be >= kv_high {thresholds['kv_high']}"
    )


def test_preemptions_distinguish_kv_from_config_bound():
    """Preemptions are the efficiency tell between the two saturated states: KV
    pressure evicts & recomputes (kv_bound), while config_bound has KV headroom
    so nothing is evicted. The scenarios must reflect that contrast."""
    assert load_scenario("kv_bound").preemptions_per_s > 0, "kv_bound must show eviction"
    assert load_scenario("config_bound").preemptions_per_s == 0, (
        "config_bound has KV headroom -> no preemptions (else it looks KV-bound)"
    )


def test_vision_scenario_exercises_encoder_cache():
    """The vision scenario must drive the multimodal/encoder cache so the
    mm_cache_hit_ratio rule and dashboard have something to show."""
    sc = load_scenario("vision")
    assert sc.mm_items_per_s > 0, "vision scenario must query the mm cache"
    assert 0 < sc.mm_cache_hit_ratio <= 1


def test_cache_hit_ratios_are_fractions():
    """Every scenario's cache hit ratios must be valid fractions [0,1]."""
    for name in ("healthy", "hw_bound", "kv_bound", "config_bound", "idle", "vision"):
        sc = load_scenario(name)
        assert 0 <= sc.prefix_cache_hit_ratio <= 1, f"{name}: bad prefix_hit_ratio"
        assert 0 <= sc.mm_cache_hit_ratio <= 1, f"{name}: bad mm_hit_ratio"


def test_phase_means_are_within_inference():
    """Prefill and decode are sub-phases of the RUNNING (inference) phase, so each
    mean must be <= the inference mean. This is what keeps
    vllm_instance:prefill_time_fraction:ratio5m inside [0,1] against the mock."""
    for name in ("healthy", "hw_bound", "kv_bound", "config_bound", "idle", "vision"):
        lm = load_scenario(name).latency_means
        prefill = lm.get("prefill_time_seconds", 0.0)
        decode = lm.get("decode_time_seconds", 0.0)
        inference = lm.get("inference_time_seconds", 0.0)
        assert prefill <= inference + 1e-9, f"{name}: prefill {prefill} > inference {inference}"
        assert decode <= inference + 1e-9, f"{name}: decode {decode} > inference {inference}"


def _model_max_tensor():
    """Map each dev model to the max tensor activity of its pinned GPUs, exactly
    as the GPU<->model bridge would compute it."""
    pins = load_gpu_pinning(os.path.join(_ROOT, "config", "dev", "gpu_pinning.dev.yml"))
    fleet = load_dcgm_scenario("dcgm_dev_fleet")
    by_gpu = {(g.hostname, g.gpu): g.tensor_active for g in fleet.gpus}
    out = {}
    for p in pins:
        t = by_gpu.get((p.hostname, p.gpu))
        if t is not None:
            out[p.model] = max(out.get(p.model, 0.0), t)
    return out


def test_dev_fleet_tensor_splits_hw_from_config(thresholds):
    """The DCGM dev fleet must pair the hw_bound model with a PEGGED GPU and the
    config_bound model with an IDLE-compute GPU, so the verdict splits correctly
    once the (Hostname,gpu) bridge attributes tensor activity to each model."""
    tensor = _model_max_tensor()
    hw_model = "llama-3.1-70b-instruct"      # the hw_bound instance's model
    cfg_model = "qwen2.5-7b-instruct"        # the config_bound instance's model
    assert tensor.get(hw_model, 0) >= thresholds["tensor_high"], (
        f"{hw_model} pinned GPU tensor {tensor.get(hw_model)} must be >= tensor_high "
        f"{thresholds['tensor_high']} so it reads HW-bound, not KV-bound"
    )
    assert tensor.get(cfg_model, 1) < thresholds["tensor_high"], (
        f"{cfg_model} pinned GPU tensor {tensor.get(cfg_model)} must be < tensor_high "
        f"(config-bound: compute idle despite a queue)"
    )
