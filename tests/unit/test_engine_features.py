"""Unit tests for the engine-advisor matrix (config/engine_features.yml).

Guards the honesty contract: it stays a CITED, structured advisory (every row has a
source and targets a real bottleneck state), and the generated info-metric file
cannot silently drift from the config.
"""

from __future__ import annotations

import yaml

from fleetlm.config import load_engine_features
from fleetlm.config.errors import ConfigError
from fleetlm.config.loader import ENGINE_FEATURE_TARGETS
from fleetlm.pinning.gen_targets import render_engine_features

import pytest


def _config_path(repo_root):
    return str(repo_root / "config" / "engine_features.yml")


def test_loads_and_is_nonempty(repo_root):
    feats = load_engine_features(_config_path(repo_root))
    assert feats, "engine_features.yml should ship a starter matrix"


def test_every_feature_is_cited_and_targets_a_real_state(repo_root):
    for f in load_engine_features(_config_path(repo_root)):
        assert f.framework and f.feature, "framework/feature required"
        assert f.source.startswith("http"), f"{f.framework}/{f.feature}: needs a real source URL"
        assert f.targets in ENGINE_FEATURE_TARGETS, f"bad targets {f.targets!r}"


def test_covers_the_rival_engines(repo_root):
    frameworks = {f.framework for f in load_engine_features(_config_path(repo_root))}
    # The whole point is cross-engine advice, so the rivals must be represented.
    assert {"vllm", "trtllm", "sglang"} <= frameworks


def test_missing_file_returns_empty(tmp_path):
    assert load_engine_features(str(tmp_path / "nope.yml")) == []


def test_invalid_target_is_rejected(tmp_path):
    p = tmp_path / "bad.yml"
    p.write_text(
        "features:\n"
        "  - framework: x\n    feature: y\n    targets: not_a_state\n    source: http://x\n"
    )
    with pytest.raises(ConfigError):
        load_engine_features(str(p))


def test_missing_source_is_rejected(tmp_path):
    p = tmp_path / "bad.yml"
    p.write_text("features:\n  - framework: x\n    feature: y\n    targets: any\n")
    with pytest.raises(ConfigError):
        load_engine_features(str(p))


def test_features_must_be_a_list(tmp_path):
    p = tmp_path / "bad.yml"
    p.write_text("features: not_a_list\n")
    with pytest.raises(ConfigError) as exc:
        load_engine_features(str(p))
    assert "'features' must be a list" in str(exc.value)


def test_feature_entry_must_be_a_mapping(tmp_path):
    p = tmp_path / "bad.yml"
    p.write_text("features:\n  - just-a-string\n")
    with pytest.raises(ConfigError) as exc:
        load_engine_features(str(p))
    assert "each feature must be a mapping" in str(exc.value)


def test_generated_rules_file_matches_config(repo_root):
    """The committed prometheus/rules/engine_features.yml must equal what the
    renderer produces from config — so `make gen-targets` output can't drift."""
    feats = load_engine_features(_config_path(repo_root))
    expected = render_engine_features(feats)
    with open(repo_root / "prometheus" / "rules" / "engine_features.yml", "r", encoding="utf-8") as fh:
        committed = yaml.safe_load(fh)
    assert committed == expected, "run `make gen-targets` — engine_features.yml is stale"


def test_render_empty_features_is_empty_groups():
    """No features (or a fresh checkout without the file) -> a valid, empty rules
    doc, so the stack still loads and the advisor just shows nothing."""
    assert render_engine_features([]) == {"groups": []}


def test_render_emits_one_info_metric_rule_per_feature(repo_root):
    feats = load_engine_features(_config_path(repo_root))
    doc = render_engine_features(feats)
    rules = doc["groups"][0]["rules"]
    assert len(rules) == len(feats)
    for rule in rules:
        assert rule["record"] == "engine_feature"
        assert rule["expr"] == "vector(1)"
        assert set(rule["labels"]) == {"framework", "targets", "feature", "note", "source"}


def test_advisor_dashboard_queries_the_info_metric(repo_root):
    """The advisor dashboard must read exactly the record name the renderer emits,
    or its feature table would be empty against a real Prometheus."""
    import json

    path = repo_root / "grafana" / "dashboards" / "engineer" / "engine-advisor.json"
    with open(path, "r", encoding="utf-8") as fh:
        dash = json.load(fh)
    exprs = [
        t.get("expr", "")
        for panel in dash.get("panels", [])
        for t in panel.get("targets", [])
    ]
    assert any(e.strip() == "engine_feature" for e in exprs), (
        "engine-advisor.json must query the engine_feature info-metric"
    )
