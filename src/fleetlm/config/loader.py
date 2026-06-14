"""Typed loaders for the YAML config files under ``config/``.

Two foundational configs are handled here:

* ``metrics_map.yml``  -- canonical metric-role -> actual metric-name mapping.
  vLLM renamed several metrics between its v0 and v1 engines (e.g.
  ``time_per_output_token_seconds`` -> ``inter_token_latency_seconds``). Rules
  and dashboards reference the *canonical* names; if a cluster runs an older
  vLLM the operator either edits this map or normalises names at scrape time
  with ``metric_relabel_configs`` (see prometheus/prometheus.yml). This map is
  also the single source of truth the mock emits from and the catalog test
  checks against.

* ``thresholds.yml``   -- alert thresholds, kept out of the rule files so they
  can be tuned per environment without touching PromQL.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Dict, Set

import yaml

from .errors import ConfigError

# Metric roles the rest of the system relies on. Every role here MUST be present
# in metrics_map.yml; a missing role is a hard error (fail fast, not at scrape).
REQUIRED_VLLM_ROLES = {
    "requests_running",
    "requests_waiting",
    "kv_cache_usage",
    "ttft_seconds",
    "inter_token_latency_seconds",
    "e2e_latency_seconds",
    "queue_time_seconds",
    "prompt_tokens_total",
    "generation_tokens_total",
    "request_success_total",
}
REQUIRED_DCGM_ROLES = {
    "gpu_temp",
    "tensor_active",
    "gr_engine_active",
    "power_usage",
    "vram_used",
    "vram_free",
}


def load_yaml(path: str) -> Dict[str, Any]:
    """Load a YAML file into a dict, with operator-friendly errors."""
    if not os.path.exists(path):
        raise ConfigError(f"config file not found: {path}")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
    except yaml.YAMLError as exc:  # pragma: no cover - passthrough of parser msg
        raise ConfigError(f"{path}: invalid YAML: {exc}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: expected a YAML mapping at the top level")
    return data


def _require_str_map(raw: Any, *, where: str, required: Set[str]) -> Dict[str, str]:
    if not isinstance(raw, dict):
        raise ConfigError(f"{where}: expected a mapping of role -> metric name")
    out: Dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(value, str) or not value.strip():
            raise ConfigError(f"{where}.{key}: metric name must be a non-empty string")
        out[str(key)] = value.strip()
    missing = sorted(required - set(out))
    if missing:
        raise ConfigError(f"{where}: missing required roles: {', '.join(missing)}")
    return out


@dataclass(frozen=True)
class MetricsMap:
    """Canonical metric-role -> actual metric-name mapping."""

    vllm: Dict[str, str] = field(default_factory=dict)
    dcgm: Dict[str, str] = field(default_factory=dict)
    model_label: str = "model_name"

    def canonical_metric_names(self) -> Set[str]:
        """All real metric names referenced, for the dashboard/rule catalog test."""
        return set(self.vllm.values()) | set(self.dcgm.values())


def load_metrics_map(path: str) -> MetricsMap:
    data = load_yaml(path)
    vllm = _require_str_map(
        data.get("vllm", {}), where=f"{path}:vllm", required=REQUIRED_VLLM_ROLES
    )
    dcgm = _require_str_map(
        data.get("dcgm", {}), where=f"{path}:dcgm", required=REQUIRED_DCGM_ROLES
    )
    model_label = data.get("model_label", "model_name")
    if not isinstance(model_label, str) or not model_label.strip():
        raise ConfigError(f"{path}: model_label must be a non-empty string")
    return MetricsMap(vllm=vllm, dcgm=dcgm, model_label=model_label.strip())


@dataclass(frozen=True)
class VllmTarget:
    """One vLLM instance to scrape. `instance` is the unique, stable label."""

    instance: str
    model: str
    host: str
    port: int
    metrics_path: str = "/metrics"

    @property
    def address(self) -> str:
        return f"{self.host}:{self.port}"


def load_vllm_targets(path: str) -> "list[VllmTarget]":
    data = load_yaml(path)
    raw = data.get("instances")
    if not isinstance(raw, list) or not raw:
        raise ConfigError(f"{path}: expected a non-empty 'instances:' list")
    targets = []
    seen = set()
    for i, entry in enumerate(raw):
        where = f"{path}:instances[{i}]"
        if not isinstance(entry, dict):
            raise ConfigError(f"{where}: each instance must be a mapping")
        for required in ("instance", "model", "host", "port"):
            if required not in entry or entry[required] in (None, ""):
                raise ConfigError(f"{where}: missing required field '{required}'")
        instance = str(entry["instance"])
        if instance in seen:
            raise ConfigError(f"{where}: duplicate instance id '{instance}' (must be unique)")
        seen.add(instance)
        try:
            port = int(entry["port"])
        except (TypeError, ValueError):
            raise ConfigError(f"{where}.port: must be an integer")
        targets.append(
            VllmTarget(
                instance=instance,
                model=str(entry["model"]),
                host=str(entry["host"]),
                port=port,
                metrics_path=str(entry.get("metrics_path", "/metrics")),
            )
        )
    return targets


@dataclass(frozen=True)
class GpuPin:
    """One (model/instance) <-> one GPU pin. The bridge joins on (hostname, gpu)."""

    instance: str
    model: str
    hostname: str
    gpu: str
    uuid: str = ""


def load_gpu_pinning(path: str) -> "list[GpuPin]":
    """Flatten gpu_pinning.yml into per-GPU pins. Missing/empty -> [] (valid).

    The system must run with no pinning defined, so this never raises just
    because the map is empty — only when an entry is structurally malformed.
    """
    if not os.path.exists(path):
        return []
    data = load_yaml(path)
    raw = data.get("pinning") or []
    if not isinstance(raw, list):
        raise ConfigError(f"{path}: 'pinning' must be a list")
    pins: "list[GpuPin]" = []
    for i, entry in enumerate(raw):
        where = f"{path}:pinning[{i}]"
        if not isinstance(entry, dict):
            raise ConfigError(f"{where}: each entry must be a mapping")
        for required in ("instance", "model", "gpus"):
            if required not in entry or entry[required] in (None, ""):
                raise ConfigError(f"{where}: missing required field '{required}'")
        gpus = entry["gpus"]
        if not isinstance(gpus, list) or not gpus:
            raise ConfigError(f"{where}.gpus: expected a non-empty list")
        for j, g in enumerate(gpus):
            gw = f"{where}.gpus[{j}]"
            if not isinstance(g, dict) or not g.get("hostname") or g.get("gpu") in (None, ""):
                raise ConfigError(f"{gw}: each gpu needs 'hostname' and 'gpu'")
            pins.append(
                GpuPin(
                    instance=str(entry["instance"]),
                    model=str(entry["model"]),
                    hostname=str(g["hostname"]),
                    gpu=str(g["gpu"]),
                    uuid=str(g.get("uuid", "")),
                )
            )
    return pins


@dataclass(frozen=True)
class DcgmTarget:
    host: str
    port: int = 9400

    @property
    def address(self) -> str:
        return f"{self.host}:{self.port}"


def load_dcgm_targets(path: str) -> "list[DcgmTarget]":
    """DCGM exporter scrape targets. Missing -> [] (valid)."""
    if not os.path.exists(path):
        return []
    data = load_yaml(path)
    raw = data.get("targets") or []
    if not isinstance(raw, list):
        raise ConfigError(f"{path}: 'targets' must be a list")
    out: "list[DcgmTarget]" = []
    for i, entry in enumerate(raw):
        where = f"{path}:targets[{i}]"
        if not isinstance(entry, dict) or not entry.get("host"):
            raise ConfigError(f"{where}: each target needs a 'host'")
        try:
            port = int(entry.get("port", 9400))
        except (TypeError, ValueError):
            raise ConfigError(f"{where}.port: must be an integer")
        out.append(DcgmTarget(host=str(entry["host"]), port=port))
    return out


@dataclass(frozen=True)
class Thresholds:
    """Alert thresholds. Load-gating fields prevent idle-hour false positives."""

    # Throughput collapse: only meaningful while there is demand in flight.
    low_throughput_tokens_per_s: float = 5.0
    min_inflight_for_throughput_alert: float = 1.0
    # Queue pressure.
    queue_depth_warn: float = 10.0
    queue_wait_seconds_p99: float = 5.0
    # Reliability: fraction of LiteLLM requests failing, load-gated by volume.
    error_rate_warn: float = 0.05
    min_requests_for_error_alert: float = 10.0
    # Durations (Prometheus "for:" style strings).
    model_down_for: str = "2m"
    queue_high_for: str = "5m"
    error_high_for: str = "10m"

    @staticmethod
    def from_dict(data: Dict[str, Any], *, where: str) -> "Thresholds":
        defaults = Thresholds()
        known = set(vars(defaults))
        unknown = set(data) - known
        if unknown:
            raise ConfigError(f"{where}: unknown threshold keys: {', '.join(sorted(unknown))}")
        merged: Dict[str, Any] = {**vars(defaults), **data}
        return Thresholds(**merged)


def load_thresholds(path: str) -> Thresholds:
    return Thresholds.from_dict(load_yaml(path), where=path)


# Bottleneck states a feature may target (mirrors prometheus/rules/bottleneck.yml
# plus "any"). Kept here so the loader can validate engine_features.yml offline.
ENGINE_FEATURE_TARGETS = {"hw_bound", "kv_bound", "config_bound", "healthy", "any"}


@dataclass(frozen=True)
class EngineFeature:
    """One advisory row: an engine strength relevant to a measured bottleneck.

    ADVISORY ONLY — never a performance prediction (see config/engine_features.yml).
    """

    framework: str
    feature: str
    targets: str
    note: str = ""
    source: str = ""


def load_engine_features(path: str) -> "list[EngineFeature]":
    """Load the engine capability matrix. Missing/empty -> [] (valid). Every entry
    needs framework/feature/source and a `targets` in ENGINE_FEATURE_TARGETS so the
    advisor stays honest and citable."""
    if not os.path.exists(path):
        return []
    data = load_yaml(path)
    raw = data.get("features") or []
    if not isinstance(raw, list):
        raise ConfigError(f"{path}: 'features' must be a list")
    out: "list[EngineFeature]" = []
    for i, entry in enumerate(raw):
        where = f"{path}:features[{i}]"
        if not isinstance(entry, dict):
            raise ConfigError(f"{where}: each feature must be a mapping")
        for required in ("framework", "feature", "source"):
            if not str(entry.get(required, "")).strip():
                raise ConfigError(f"{where}: missing required field '{required}'")
        targets = str(entry.get("targets", "")).strip()
        if targets not in ENGINE_FEATURE_TARGETS:
            raise ConfigError(
                f"{where}.targets: must be one of {sorted(ENGINE_FEATURE_TARGETS)}, got {targets!r}"
            )
        out.append(
            EngineFeature(
                framework=str(entry["framework"]).strip(),
                feature=str(entry["feature"]).strip(),
                targets=targets,
                note=str(entry.get("note", "")).strip(),
                source=str(entry["source"]).strip(),
            )
        )
    return out
