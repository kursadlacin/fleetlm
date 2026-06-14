"""Unit tests for the file_sd generator and the vLLM targets loader."""

from __future__ import annotations

import pytest

import json

import yaml

from fleetlm.config import load_dcgm_targets, load_gpu_pinning, load_vllm_targets
from fleetlm.config.errors import ConfigError
from fleetlm.pinning.gen_targets import (
    main as gen_main,
    render_dcgm_file_sd,
    render_pinning_rules,
    render_vllm_file_sd,
)


def test_example_targets_render(config_dir):
    targets = load_vllm_targets(str(config_dir / "vllm_targets.yml.example"))
    groups = render_vllm_file_sd(targets)
    assert len(groups) == len(targets) >= 3
    g0 = groups[0]
    assert g0["targets"] == ["10.0.0.11:8000"]
    assert g0["labels"]["model"] == "llama-3.1-8b-instruct"
    assert g0["labels"]["vllm_instance"] == "llama3-8b-a"
    # Default metrics path -> no override label emitted.
    assert "__metrics_path__" not in g0["labels"]


def test_duplicate_instance_rejected(tmp_path):
    p = tmp_path / "t.yml"
    p.write_text(
        "instances:\n"
        "  - {instance: a, model: m, host: h, port: 8000}\n"
        "  - {instance: a, model: m2, host: h2, port: 8001}\n"
    )
    with pytest.raises(ConfigError) as exc:
        load_vllm_targets(str(p))
    assert "duplicate instance" in str(exc.value)


def test_missing_field_rejected(tmp_path):
    p = tmp_path / "t.yml"
    p.write_text("instances:\n  - {instance: a, model: m, host: h}\n")  # no port
    with pytest.raises(ConfigError) as exc:
        load_vllm_targets(str(p))
    assert "port" in str(exc.value)


def test_custom_metrics_path_emitted(tmp_path):
    p = tmp_path / "t.yml"
    p.write_text(
        "instances:\n"
        "  - {instance: a, model: m, host: h, port: 8000, metrics_path: /custom}\n"
    )
    groups = render_vllm_file_sd(load_vllm_targets(str(p)))
    assert groups[0]["labels"]["__metrics_path__"] == "/custom"


def test_dcgm_file_sd_render(repo_root):
    targets = load_dcgm_targets(str(repo_root / "config" / "dev" / "dcgm_targets.dev.yml"))
    groups = render_dcgm_file_sd(targets)
    assert groups == [{"targets": ["dcgm-mock:9400"]}]


def test_dcgm_missing_file_is_empty(tmp_path):
    assert load_dcgm_targets(str(tmp_path / "nope.yml")) == []


def test_dcgm_file_sd_empty_targets():
    # No DCGM targets -> empty file_sd (Prometheus tolerates an empty list).
    assert render_dcgm_file_sd([]) == []


def test_pinning_rules_render(repo_root):
    pins = load_gpu_pinning(str(repo_root / "config" / "dev" / "gpu_pinning.dev.yml"))
    doc = render_pinning_rules(pins)
    rules = doc["groups"][0]["rules"]
    # 8b(1) + 70b(2) + qwen(1) = 4 GPU pins -> 4 model_gpu series.
    assert len(rules) == 4
    assert all(r["record"] == "model_gpu" and r["expr"] == "vector(1)" for r in rules)
    labels = rules[0]["labels"]
    assert {"model", "vllm_instance", "Hostname", "gpu"} <= set(labels)


def test_empty_pinning_yields_empty_groups(tmp_path):
    # Missing file -> no pins -> empty (but valid) rules doc; stack still runs.
    doc = render_pinning_rules(load_gpu_pinning(str(tmp_path / "none.yml")))
    assert doc == {"groups": []}


def test_main_writes_all_artifacts(tmp_path):
    """End-to-end CLI: main() reads config and writes file_sd JSON + the pinning
    and engine-feature info-metric rule files. This is the actual `make gen-targets`
    entrypoint, otherwise only exercised by hand."""
    cfg = tmp_path / "cfg"
    out = tmp_path / "out"
    cfg.mkdir()
    (cfg / "targets.yml").write_text(
        "instances:\n"
        "  - {instance: i1, model: m1, host: 10.0.0.1, port: 8000}\n"
        "  - {instance: i2, model: m2, host: 10.0.0.2, port: 8000}\n"
    )
    (cfg / "dcgm.yml").write_text("targets:\n  - {host: gpu-1, port: 9400}\n")
    (cfg / "pinning.yml").write_text(
        "pinning:\n  - {instance: i2, model: m2, gpus: [{hostname: gpu-1, gpu: '0'}]}\n"
    )
    (cfg / "features.yml").write_text(
        "features:\n  - {framework: vllm, feature: F, targets: any, source: http://x}\n"
    )

    gen_main([
        "--targets", str(cfg / "targets.yml"),
        "--dcgm-targets", str(cfg / "dcgm.yml"),
        "--pinning", str(cfg / "pinning.yml"),
        "--features", str(cfg / "features.yml"),
        "--out", str(out / "vllm.json"),
        "--dcgm-out", str(out / "dcgm.json"),
        "--rules-out", str(out / "pinning.yml"),
        "--features-out", str(out / "engine_features.yml"),
    ])

    vllm = json.loads((out / "vllm.json").read_text())
    assert {g["labels"]["vllm_instance"] for g in vllm} == {"i1", "i2"}
    assert vllm[0]["targets"] == ["10.0.0.1:8000"]

    dcgm = json.loads((out / "dcgm.json").read_text())
    assert dcgm == [{"targets": ["gpu-1:9400"]}]

    pin = yaml.safe_load((out / "pinning.yml").read_text())
    pin_rules = pin["groups"][0]["rules"]
    assert pin_rules[0]["record"] == "model_gpu"
    assert pin_rules[0]["labels"]["model"] == "m2"

    feats = yaml.safe_load((out / "engine_features.yml").read_text())
    feat_rules = feats["groups"][0]["rules"]
    assert feat_rules[0]["record"] == "engine_feature"
    assert feat_rules[0]["labels"]["framework"] == "vllm"
