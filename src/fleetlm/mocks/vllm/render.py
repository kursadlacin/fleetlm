"""Render vLLM-format Prometheus metrics text for one instance.

Pure and deterministic: given the metric-name map, the model label, a scenario,
and an elapsed time, it returns the exact /metrics body. Counters scale with
elapsed seconds so that rate()/increase() over a scrape window yield the
scenario's configured rates — this is what makes throughput dashboards and rule
tests meaningful without a real GPU.
"""

from __future__ import annotations

import math
from typing import List, Sequence, Tuple

from ...config.loader import MetricsMap
from .scenario import LATENCY_ROLES, VllmScenario

# Histogram bucket upper bounds (seconds). Any monotonic set works for a mock;
# the range extends well past 10s so high-latency scenarios (queue waits under
# saturation) land in a finite bucket instead of clamping p99 at the top bound.
_LE_BUCKETS = [
    0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5,
    0.75, 1.0, 2.5, 5.0, 7.5, 10.0, 15.0, 20.0, 30.0, 45.0, 60.0, 120.0,
]

Pairs = Sequence[Tuple[str, str]]


def _num(value: float) -> str:
    """Format a number for Prometheus text (int when whole, else float)."""
    if value == int(value):
        return str(int(value))
    return repr(float(value))


def _labels(pairs: Pairs) -> str:
    return "{" + ",".join('{0}="{1}"'.format(k, val) for k, val in pairs) + "}"


def _exp_cumulative(le: float, mean: float, total: float) -> float:
    """Cumulative count at bucket `le` assuming an exponential(mean) latency."""
    if total <= 0:
        return 0.0
    if mean <= 0:
        # All mass at ~0 -> every finite bucket already contains everything.
        return total
    return total * (1.0 - math.exp(-le / mean))


def render(
    mm: MetricsMap,
    model: str,
    scenario: VllmScenario,
    elapsed_seconds: float,
    engine: str = "0",
) -> str:
    elapsed = max(0.0, float(elapsed_seconds))
    ml = mm.model_label
    v = mm.vllm
    # vLLM v1 attaches `engine` (the engine index) to EVERY metric alongside
    # model_name; mirror that so the mock exercises the same label cardinality the
    # recording rules must aggregate away (see tests/conformance/reference).
    base: Pairs = [(ml, model), ("engine", engine)]
    lines: List[str] = []

    def gauge(role: str, value: float) -> None:
        name = v[role]
        lines.append(f"# TYPE {name} gauge")
        lines.append(f"{name}{_labels(base)} {_num(value)}")

    def counter(role: str, value: float) -> None:
        name = v[role]
        lines.append(f"# TYPE {name} counter")
        lines.append(f"{name}{_labels(base)} {_num(value)}")

    # --- gauges ---
    gauge("requests_running", scenario.requests_running)
    gauge("requests_waiting", scenario.requests_waiting)
    gauge("kv_cache_usage", scenario.kv_cache_usage)

    # --- cache-config info gauge (value 1) ---
    # Upstream quirk (see tests/conformance/reference/vllm_v1_metrics.yaml): its
    # labels are CacheConfig fields + engine, WITHOUT model_name. Optional role —
    # skipped when an operator's metrics_map predates it.
    cache_info = v.get("cache_config_info")
    if cache_info:
        info_labels: Pairs = [
            ("block_size", str(scenario.cache_block_size)),
            ("engine", engine),
            ("num_gpu_blocks", str(scenario.cache_num_gpu_blocks)),
        ]
        lines.append(f"# TYPE {cache_info} gauge")
        lines.append(f"{cache_info}{_labels(info_labels)} 1")

    # --- token counters ---
    counter("generation_tokens_total", math.floor(scenario.generation_tokens_per_s * elapsed))
    prompt_tokens = math.floor(scenario.prompt_tokens_per_s * elapsed)
    counter("prompt_tokens_total", prompt_tokens)

    # --- efficiency counters (prefix/mm cache, preemptions) ---
    # Cached prefill tokens == prefix-cache hits; every prompt token is a query.
    cached = math.floor(prompt_tokens * scenario.prefix_cache_hit_ratio)
    counter("prompt_tokens_cached_total", cached)
    counter("prefix_cache_queries_total", prompt_tokens)
    counter("prefix_cache_hits_total", cached)
    mm_queries = math.floor(scenario.mm_items_per_s * elapsed)
    counter("mm_cache_queries_total", mm_queries)
    counter("mm_cache_hits_total", math.floor(mm_queries * scenario.mm_cache_hit_ratio))
    counter("num_preemptions_total", math.floor(scenario.preemptions_per_s * elapsed))

    # --- completed requests, split by finish_reason ---
    total_requests = scenario.requests_per_s * elapsed
    name = v["request_success_total"]
    lines.append(f"# TYPE {name} counter")
    for reason, frac in sorted(scenario.finish_reasons.items()):
        cnt = math.floor(total_requests * frac)
        lines.append(f"{name}{_labels(list(base) + [('finished_reason', reason)])} {_num(cnt)}")

    # --- latency histograms ---
    for role in LATENCY_ROLES:
        hname = v[role]
        mean = scenario.latency_means.get(role, 0.0)
        count = math.floor(total_requests)
        lines.append(f"# TYPE {hname} histogram")
        for le in _LE_BUCKETS:
            cum = math.floor(_exp_cumulative(le, mean, count))
            lines.append(f"{hname}_bucket{_labels(list(base) + [('le', _num(le))])} {_num(cum)}")
        lines.append(f"{hname}_bucket{_labels(list(base) + [('le', '+Inf')])} {_num(count)}")
        lines.append(f"{hname}_sum{_labels(base)} {_num(round(count * mean, 6))}")
        lines.append(f"{hname}_count{_labels(base)} {_num(count)}")

    return "\n".join(lines) + "\n"
