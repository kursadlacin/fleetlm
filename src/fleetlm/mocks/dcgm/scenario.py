"""Parse a DCGM mock scenario: a fleet inventory of GPUs and their gauge values.

The (hostname, gpu, uuid) identities MUST line up with config/gpu_pinning.yml so
the bridge join (on Hostname+gpu) can attribute GPU metrics to a model. Values
are static gauges (GPU physical state doesn't need time evolution for testing).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import List

import yaml

from ...config.errors import ConfigError
from .. import scenario_dir


@dataclass(frozen=True)
class GpuSample:
    hostname: str
    gpu: str
    uuid: str
    temp_c: float = 40.0
    tensor_active: float = 0.0  # ratio 0..1 (real tensor-pipe activity)
    gr_engine_active: float = 0.0
    dram_active: float = 0.0    # ratio 0..1 (HBM memory-bandwidth activity)
    power_w: float = 100.0
    # DCGM_FI_DEV_FB_USED/FREE are reported in MiB (not bytes) — keep the mock's
    # units faithful to the real exporter.
    vram_used_mib: float = 0.0
    vram_free_mib: float = 0.0
    # Health / reliability.
    clock_throttle_reasons: float = 0.0  # bitmask: 1 idle, 2 app-clocks, >=32 thermal/power
    ecc_sbe_total: float = 0.0           # single-bit ECC (correctable)
    ecc_dbe_total: float = 0.0           # double-bit ECC (uncorrectable)
    xid_errors: float = 0.0              # last XID error code (0 = none)
    gpu_model: str = "NVIDIA H100"


@dataclass(frozen=True)
class DcgmScenario:
    name: str
    description: str = ""
    gpus: List[GpuSample] = field(default_factory=list)


def _resolve(name_or_path: str) -> str:
    if os.path.sep in name_or_path or name_or_path.endswith((".yml", ".yaml")):
        return name_or_path
    return os.path.join(scenario_dir(), f"{name_or_path}.yml")


def load_dcgm_scenario(name_or_path: str) -> DcgmScenario:
    path = _resolve(name_or_path)
    if not os.path.exists(path):
        raise ConfigError(f"DCGM scenario not found: {path}")
    with open(path, "r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: scenario must be a mapping")
    raw_gpus = data.get("gpus") or []
    if not isinstance(raw_gpus, list):
        raise ConfigError(f"{path}: 'gpus' must be a list")

    gpus = []
    for i, g in enumerate(raw_gpus):
        where = f"{path}:gpus[{i}]"
        if not isinstance(g, dict):
            raise ConfigError(f"{where}: each gpu must be a mapping")
        for required in ("hostname", "gpu", "uuid"):
            if not g.get(required):
                raise ConfigError(f"{where}: missing required field '{required}'")
        gpus.append(
            GpuSample(
                hostname=str(g["hostname"]),
                gpu=str(g["gpu"]),
                uuid=str(g["uuid"]),
                temp_c=float(g.get("temp_c", 40.0)),
                tensor_active=float(g.get("tensor_active", 0.0)),
                gr_engine_active=float(g.get("gr_engine_active", 0.0)),
                dram_active=float(g.get("dram_active", 0.0)),
                power_w=float(g.get("power_w", 100.0)),
                vram_used_mib=float(g.get("vram_used_mib", 0.0)),
                vram_free_mib=float(g.get("vram_free_mib", 0.0)),
                clock_throttle_reasons=float(g.get("clock_throttle_reasons", 0.0)),
                ecc_sbe_total=float(g.get("ecc_sbe_total", 0.0)),
                ecc_dbe_total=float(g.get("ecc_dbe_total", 0.0)),
                xid_errors=float(g.get("xid_errors", 0.0)),
                gpu_model=str(g.get("gpu_model", "NVIDIA H100")),
            )
        )
    return DcgmScenario(
        name=str(data.get("name", os.path.basename(path))),
        description=str(data.get("description", "")),
        gpus=gpus,
    )
