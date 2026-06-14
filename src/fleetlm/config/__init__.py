"""Configuration loading and validation.

Everything environment-specific (hosts, ports, GPU assignments, thresholds,
metric names) lives in YAML under ``config/`` and is parsed here into typed,
validated objects. Nothing is hardcoded — the person bringing the stack up on
the internal network adapts the YAML, not the code.
"""

from .errors import ConfigError
from .loader import (
    DcgmTarget,
    EngineFeature,
    GpuPin,
    MetricsMap,
    Thresholds,
    VllmTarget,
    load_dcgm_targets,
    load_engine_features,
    load_gpu_pinning,
    load_metrics_map,
    load_thresholds,
    load_vllm_targets,
    load_yaml,
)

__all__ = [
    "ConfigError",
    "DcgmTarget",
    "EngineFeature",
    "GpuPin",
    "MetricsMap",
    "Thresholds",
    "VllmTarget",
    "load_dcgm_targets",
    "load_engine_features",
    "load_gpu_pinning",
    "load_metrics_map",
    "load_thresholds",
    "load_vllm_targets",
    "load_yaml",
]
