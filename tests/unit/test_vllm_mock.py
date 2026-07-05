"""Unit tests for the vLLM mock: scenario loading + metric rendering.

The rendered text is validated by the real prometheus_client parser, so we know
Prometheus would accept it — no live scrape needed.
"""

from __future__ import annotations

import pytest
from prometheus_client.parser import text_string_to_metric_families

from fleetlm.config import load_metrics_map
from fleetlm.config.errors import ConfigError
from fleetlm.mocks.vllm.render import _exp_cumulative, render
from fleetlm.mocks.vllm.scenario import load_scenario


@pytest.fixture(scope="module")
def mm(config_dir):
    return load_metrics_map(str(config_dir / "metrics_map.yml"))


def _samples(text):
    """Flatten parsed families into {(name, frozenset(labels)): value}."""
    out = {}
    for fam in text_string_to_metric_families(text):
        for s in fam.samples:
            out[(s.name, frozenset(s.labels.items()))] = s.value
    return out


def test_all_named_scenarios_load():
    for name in ("healthy", "hw_bound", "kv_bound", "config_bound", "idle"):
        sc = load_scenario(name)
        assert sc.name == name


def test_unknown_latency_role_rejected(tmp_path):
    p = tmp_path / "bad.yml"
    p.write_text("name: bad\nlatency_means:\n  not_a_role: 1.0\n")
    with pytest.raises(ConfigError):
        load_scenario(str(p))


def test_exp_cumulative_edge_and_monotonic():
    # No requests -> every bucket empty.
    assert _exp_cumulative(le=1.0, mean=0.5, total=0) == 0.0
    # Zero mean (all mass at ~0) -> every finite bucket already holds everything.
    assert _exp_cumulative(le=0.001, mean=0.0, total=100) == 100
    # Normal exponential: cumulative count rises with le, bounded by total.
    lo = _exp_cumulative(le=0.1, mean=1.0, total=100)
    hi = _exp_cumulative(le=2.0, mean=1.0, total=100)
    assert 0 < lo < hi <= 100


def test_scenario_not_found(tmp_path):
    with pytest.raises(ConfigError) as exc:
        load_scenario(str(tmp_path / "nope.yml"))
    assert "not found" in str(exc.value)


def test_non_mapping_scenario_rejected(tmp_path):
    p = tmp_path / "bad.yml"
    p.write_text("- a\n- b\n")
    with pytest.raises(ConfigError) as exc:
        load_scenario(str(p))
    assert "must be a mapping" in str(exc.value)


def test_render_is_valid_prometheus_text(mm):
    sc = load_scenario("healthy")
    text = render(mm, "llama-3.1-8b-instruct", sc, elapsed_seconds=10)
    # Must parse cleanly (raises if malformed).
    samples = _samples(text)
    # vLLM v1 always carries model_name + engine on every metric.
    labels = frozenset([("model_name", "llama-3.1-8b-instruct"), ("engine", "0")])

    # Gauges reflect scenario levels.
    assert samples[("vllm:num_requests_waiting", labels)] == 0
    assert samples[("vllm:kv_cache_usage_perc", labels)] == 0.35


def test_counters_scale_with_elapsed(mm):
    sc = load_scenario("healthy")  # 1800 gen tokens/s
    labels = frozenset([("model_name", "m"), ("engine", "0")])
    s10 = _samples(render(mm, "m", sc, 10))
    s20 = _samples(render(mm, "m", sc, 20))
    key = ("vllm:generation_tokens_total", labels)
    assert s10[key] == 18000
    assert s20[key] == 36000  # doubles with elapsed -> rate() is meaningful


def test_histogram_has_inf_bucket_sum_and_count(mm):
    sc = load_scenario("hw_bound")
    text = render(mm, "m", sc, 100)
    assert 'vllm:request_queue_time_seconds_bucket{model_name="m",engine="0",le="+Inf"}' in text
    assert "vllm:request_queue_time_seconds_sum" in text
    assert "vllm:request_queue_time_seconds_count" in text


def test_idle_has_zero_throughput(mm):
    sc = load_scenario("idle")
    s = _samples(render(mm, "m", sc, 60))
    labels = frozenset([("model_name", "m"), ("engine", "0")])
    assert s[("vllm:generation_tokens_total", labels)] == 0


def test_every_series_carries_engine_label(mm):
    """Real vLLM v1 attaches `engine` to every metric; the mock must too, so the
    offline stack exercises the same label cardinality the rules aggregate away.
    vllm:cache_config_info is the upstream-verified exception: its labels are the
    CacheConfig fields + engine, with NO model_name (see the frozen reference)."""
    text = render(mm, "m", load_scenario("hw_bound"), 60)
    for (name, labels), _ in _samples(text).items():
        assert ("engine", "0") in labels, f"{name} is missing the engine label"
        if name != "vllm:cache_config_info":
            assert ("model_name", "m") in labels, f"{name} is missing model_name"


def test_cache_config_info_carries_config_labels(mm):
    """The info gauge must expose the labels llm-d's router reads (block_size,
    num_gpu_blocks) with value 1, mirroring CacheConfig.metrics_info() upstream."""
    s = _samples(render(mm, "m", load_scenario("healthy"), 60))
    labels = frozenset(
        [("block_size", "16"), ("engine", "0"), ("num_gpu_blocks", "8192")]
    )
    assert s[("vllm:cache_config_info", labels)] == 1


_ALL_SCENARIOS = ("healthy", "hw_bound", "kv_bound", "config_bound", "idle", "vision")


@pytest.mark.parametrize("scenario", _ALL_SCENARIOS)
def test_all_scenarios_render_and_emit_efficiency_metrics(mm, scenario):
    """Every shipped scenario must render valid Prometheus text AND emit the full
    efficiency metric set, so dashboards/rules have data in every mock state."""
    s = _samples(render(mm, "m", load_scenario(scenario), 100))
    names = {n for (n, _l) in s}
    for required in (
        "vllm:prompt_tokens_cached_total",
        "vllm:prefix_cache_queries_total",
        "vllm:prefix_cache_hits_total",
        "vllm:mm_cache_queries_total",
        "vllm:mm_cache_hits_total",
        "vllm:num_preemptions_total",
    ):
        assert required in names, f"{scenario}: missing {required}"


@pytest.mark.parametrize("scenario", _ALL_SCENARIOS)
def test_efficiency_counter_invariants_hold(mm, scenario):
    """Real-vLLM invariants the mock must respect: cached prefill tokens never
    exceed total, hits == cached and never exceed queries, mm hits never exceed mm
    queries, and nothing is negative. A regression here would make hit-ratio rules
    exceed 1 / go nonsensical — exactly what the efficiency dashboard would show."""
    label = frozenset([("model_name", "m"), ("engine", "0")])
    s = _samples(render(mm, "m", load_scenario(scenario), 100))

    def v(name):
        return s[(name, label)]

    total = v("vllm:prompt_tokens_total")
    cached = v("vllm:prompt_tokens_cached_total")
    queries = v("vllm:prefix_cache_queries_total")
    hits = v("vllm:prefix_cache_hits_total")
    mmq = v("vllm:mm_cache_queries_total")
    mmh = v("vllm:mm_cache_hits_total")
    pre = v("vllm:num_preemptions_total")

    assert all(x >= 0 for x in (total, cached, queries, hits, mmq, mmh, pre))
    assert cached <= total, f"{scenario}: cached {cached} > total {total}"
    assert hits == cached, f"{scenario}: prefix hits {hits} != cached {cached}"
    assert hits <= queries, f"{scenario}: hits {hits} > queries {queries}"
    assert mmh <= mmq, f"{scenario}: mm hits {mmh} > mm queries {mmq}"
