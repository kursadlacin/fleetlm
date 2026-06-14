"""Render DCGM-exporter-format Prometheus metrics text for a GPU fleet.

Pure and deterministic. Metric names come from config/metrics_map.yml (dcgm.*);
labels match the real exporter: gpu, UUID, Hostname (+ modelName).
"""

from __future__ import annotations

from typing import List

from ...config.loader import MetricsMap
from .scenario import DcgmScenario, GpuSample

# (metrics_map role, GpuSample attribute) for every emitted gauge.
_METRICS = [
    ("gpu_temp", "temp_c"),
    ("tensor_active", "tensor_active"),
    ("gr_engine_active", "gr_engine_active"),
    ("dram_active", "dram_active"),
    ("power_usage", "power_w"),
    ("vram_used", "vram_used_mib"),
    ("vram_free", "vram_free_mib"),
    ("clock_throttle_reasons", "clock_throttle_reasons"),
    ("ecc_sbe_total", "ecc_sbe_total"),
    ("ecc_dbe_total", "ecc_dbe_total"),
    ("xid_errors", "xid_errors"),
]


def _num(value: float) -> str:
    if value == int(value):
        return str(int(value))
    return repr(float(value))


def _labels(g: GpuSample) -> str:
    pairs = [
        ("gpu", g.gpu),
        ("UUID", g.uuid),
        ("Hostname", g.hostname),
        ("modelName", g.gpu_model),
    ]
    return "{" + ",".join('{0}="{1}"'.format(k, v) for k, v in pairs) + "}"


def render(mm: MetricsMap, scenario: DcgmScenario) -> str:
    d = mm.dcgm
    lines: List[str] = []
    for role, _attr in _METRICS:
        if role not in d:  # optional roles (e.g. dram_active) may be absent
            continue
        name = d[role]
        lines.append(f"# TYPE {name} gauge")
        for g in scenario.gpus:
            value = getattr(g, _attr)
            lines.append(f"{name}{_labels(g)} {_num(value)}")
    return "\n".join(lines) + "\n"
