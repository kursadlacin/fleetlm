"""Parse a vLLM mock scenario file into a typed object.

A scenario describes the *steady state* of one vLLM instance: gauge levels
(running/waiting/KV), counter rates (so rate() over time is realistic), and mean
latencies per histogram. The named scenarios under mocks/scenarios/ map directly
onto the bottleneck-verdict truth table (healthy / hw_bound / kv_bound /
config_bound / idle).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Dict

import yaml

from ...config.errors import ConfigError
from .. import scenario_dir

# Latency histogram roles (canonical roles in metrics_map.yml).
LATENCY_ROLES = (
    "ttft_seconds",
    "inter_token_latency_seconds",
    "e2e_latency_seconds",
    "queue_time_seconds",
    # Phase-split histograms — power the prefill:decode efficiency view.
    "prefill_time_seconds",
    "decode_time_seconds",
    "inference_time_seconds",
)


@dataclass(frozen=True)
class VllmScenario:
    name: str
    description: str = ""
    # Gauge levels.
    requests_running: float = 0.0
    requests_waiting: float = 0.0
    kv_cache_usage: float = 0.0  # fraction 0..1
    # Counter rates (per second) -> drive monotonic counters.
    generation_tokens_per_s: float = 0.0
    prompt_tokens_per_s: float = 0.0
    requests_per_s: float = 0.0
    preemptions_per_s: float = 0.0
    # Efficiency: prefix cache effectiveness (fraction of prompt tokens served
    # from cache) and multimodal/encoder cache (vision models).
    prefix_cache_hit_ratio: float = 0.0  # 0..1
    mm_items_per_s: float = 0.0          # queried multimodal items/s (0 for text)
    mm_cache_hit_ratio: float = 0.0      # 0..1
    # Mean latency (seconds) per histogram role.
    latency_means: Dict[str, float] = field(default_factory=dict)
    # finish_reason -> fraction of completed requests.
    finish_reasons: Dict[str, float] = field(default_factory=lambda: {"stop": 0.95, "length": 0.05})
    # Engine cache configuration (drives the vllm:cache_config_info info-gauge).
    # Defaults mirror a typical deployment; scenarios rarely need to override.
    cache_block_size: int = 16
    cache_num_gpu_blocks: int = 8192


def resolve_scenario_path(name_or_path: str) -> str:
    """Accept either a bare scenario name ('healthy') or a filesystem path."""
    if os.path.sep in name_or_path or name_or_path.endswith((".yml", ".yaml")):
        return name_or_path
    return os.path.join(scenario_dir(), f"{name_or_path}.yml")


def load_scenario(name_or_path: str) -> VllmScenario:
    path = resolve_scenario_path(name_or_path)
    if not os.path.exists(path):
        raise ConfigError(f"vLLM scenario not found: {path}")
    with open(path, "r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: scenario must be a mapping")

    gauges = data.get("gauges", {}) or {}
    rates = data.get("rates", {}) or {}
    cache = data.get("cache", {}) or {}
    cache_config = data.get("cache_config", {}) or {}
    latency = data.get("latency_means", {}) or {}
    finish = data.get("finish_reasons") or {"stop": 0.95, "length": 0.05}

    unknown_lat = set(latency) - set(LATENCY_ROLES)
    if unknown_lat:
        raise ConfigError(f"{path}: unknown latency roles: {', '.join(sorted(unknown_lat))}")

    return VllmScenario(
        name=str(data.get("name", os.path.basename(path))),
        description=str(data.get("description", "")),
        requests_running=float(gauges.get("requests_running", 0)),
        requests_waiting=float(gauges.get("requests_waiting", 0)),
        kv_cache_usage=float(gauges.get("kv_cache_usage", 0)),
        generation_tokens_per_s=float(rates.get("generation_tokens_per_s", 0)),
        prompt_tokens_per_s=float(rates.get("prompt_tokens_per_s", 0)),
        requests_per_s=float(rates.get("requests_per_s", 0)),
        preemptions_per_s=float(rates.get("preemptions_per_s", 0)),
        prefix_cache_hit_ratio=float(cache.get("prefix_hit_ratio", 0)),
        mm_items_per_s=float(cache.get("mm_items_per_s", 0)),
        mm_cache_hit_ratio=float(cache.get("mm_hit_ratio", 0)),
        latency_means={k: float(v) for k, v in latency.items()},
        finish_reasons={str(k): float(v) for k, v in finish.items()},
        cache_block_size=int(cache_config.get("block_size", 16)),
        cache_num_gpu_blocks=int(cache_config.get("num_gpu_blocks", 8192)),
    )
