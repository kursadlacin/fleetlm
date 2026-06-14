"""Render Prometheus artifacts from config/.

Produces three things, each driven entirely by config (no hardcoding):
  * prometheus/file_sd/vllm.json   -- vLLM scrape targets (model/vllm_instance labels)
  * prometheus/file_sd/dcgm.json   -- DCGM exporter scrape targets
  * prometheus/rules/pinning.yml   -- the `model_gpu{model,vllm_instance,Hostname,gpu}=1`
                                      info-metric the GPU<->model bridge joins on

Adding a model = edit vllm_targets.yml (+ optionally gpu_pinning.yml) and rerun.
An empty/absent pinning map yields an empty rules file — the stack still runs,
GPU<->model panels just show "pinning not defined".

Usage:
    python -m fleetlm.pinning.gen_targets [--targets P] [--dcgm-targets P]
        [--pinning P] [--out P] [--dcgm-out P] [--rules-out P]
"""

from __future__ import annotations

import argparse
import json
import os
from typing import Dict, List

import yaml

from ..config.loader import (
    DcgmTarget,
    EngineFeature,
    GpuPin,
    VllmTarget,
    load_dcgm_targets,
    load_engine_features,
    load_gpu_pinning,
    load_vllm_targets,
)

DEFAULT_TARGETS = os.path.join("config", "vllm_targets.yml")
DEFAULT_DCGM_TARGETS = os.path.join("config", "dcgm_targets.yml")
DEFAULT_PINNING = os.path.join("config", "gpu_pinning.yml")
DEFAULT_FEATURES = os.path.join("config", "engine_features.yml")
DEFAULT_OUT = os.path.join("prometheus", "file_sd", "vllm.json")
DEFAULT_DCGM_OUT = os.path.join("prometheus", "file_sd", "dcgm.json")
DEFAULT_RULES_OUT = os.path.join("prometheus", "rules", "pinning.yml")
DEFAULT_FEATURES_OUT = os.path.join("prometheus", "rules", "engine_features.yml")


def render_vllm_file_sd(targets: List[VllmTarget]) -> List[Dict]:
    groups = []
    for t in targets:
        labels = {"model": t.model, "vllm_instance": t.instance}
        if t.metrics_path and t.metrics_path != "/metrics":
            labels["__metrics_path__"] = t.metrics_path
        groups.append({"targets": [t.address], "labels": labels})
    return groups


def render_dcgm_file_sd(targets: List[DcgmTarget]) -> List[Dict]:
    if not targets:
        return []
    return [{"targets": [t.address for t in targets]}]


def render_pinning_rules(pins: List[GpuPin]) -> Dict:
    """Build the recording-rule doc that materialises the model_gpu join table."""
    rules = []
    for p in pins:
        labels = {
            "model": p.model,
            "vllm_instance": p.instance,
            "Hostname": p.hostname,
            "gpu": p.gpu,
        }
        if p.uuid:
            labels["UUID"] = p.uuid
        rules.append({"record": "model_gpu", "expr": "vector(1)", "labels": labels})
    if not rules:
        return {"groups": []}
    return {"groups": [{"name": "gpu_pinning", "rules": rules}]}


def render_engine_features(features: List[EngineFeature]) -> Dict:
    """Materialise the advisory matrix as an `engine_feature` info-metric (value 1)
    so the advisor dashboard can render it as a table. Empty -> no series (valid)."""
    rules = []
    for f in features:
        rules.append(
            {
                "record": "engine_feature",
                "expr": "vector(1)",
                "labels": {
                    "framework": f.framework,
                    "targets": f.targets,
                    "feature": f.feature,
                    "note": f.note,
                    "source": f.source,
                },
            }
        )
    if not rules:
        return {"groups": []}
    return {"groups": [{"name": "engine_features", "rules": rules}]}


def _write_rules_doc(path: str, doc: Dict, header: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(header)
        yaml.safe_dump(doc, fh, sort_keys=False, default_flow_style=False)


def _write_json(path: str, data) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Render Prometheus targets + pinning rules")
    ap.add_argument("--targets", default=DEFAULT_TARGETS)
    ap.add_argument("--dcgm-targets", default=DEFAULT_DCGM_TARGETS)
    ap.add_argument("--pinning", default=DEFAULT_PINNING)
    ap.add_argument("--features", default=DEFAULT_FEATURES)
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--dcgm-out", default=DEFAULT_DCGM_OUT)
    ap.add_argument("--rules-out", default=DEFAULT_RULES_OUT)
    ap.add_argument("--features-out", default=DEFAULT_FEATURES_OUT)
    args = ap.parse_args(argv)

    # Engine advisor matrix first — it depends on nothing else, so it is rendered
    # even on a fresh checkout that has not copied the vllm_targets example yet.
    features = load_engine_features(args.features)
    _write_rules_doc(
        args.features_out,
        render_engine_features(features),
        "# GENERATED by gen_targets from engine_features.yml — do not edit by hand.\n",
    )
    print(f"[gen-targets] wrote {len(features)} engine feature(s) -> {args.features_out}", flush=True)

    vllm = render_vllm_file_sd(load_vllm_targets(args.targets))
    _write_json(args.out, vllm)
    print(f"[gen-targets] wrote {len(vllm)} vLLM target(s) -> {args.out}", flush=True)

    dcgm = render_dcgm_file_sd(load_dcgm_targets(args.dcgm_targets))
    _write_json(args.dcgm_out, dcgm)
    n_dcgm = len(dcgm[0]["targets"]) if dcgm else 0
    print(f"[gen-targets] wrote {n_dcgm} DCGM target(s) -> {args.dcgm_out}", flush=True)

    pins = load_gpu_pinning(args.pinning)
    rules_doc = render_pinning_rules(pins)
    os.makedirs(os.path.dirname(args.rules_out), exist_ok=True)
    with open(args.rules_out, "w", encoding="utf-8") as fh:
        fh.write("# GENERATED by gen_targets from gpu_pinning.yml — do not edit by hand.\n")
        yaml.safe_dump(rules_doc, fh, sort_keys=False, default_flow_style=False)
    print(f"[gen-targets] wrote {len(pins)} GPU pin(s) -> {args.rules_out}", flush=True)


if __name__ == "__main__":  # pragma: no cover
    main()
