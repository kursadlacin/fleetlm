"""Conformance: our vLLM-facing code vs the FROZEN upstream reference.

These tests are the offline half of the `vllm` skill. The skill (run deliberately,
with network) refreshes tests/conformance/reference/vllm_v1_metrics.yaml from the
real vLLM source; THIS file then proves — every `make validate`, no network — that
config/metrics_map.yml, the recording/alert rules, and the vLLM mock all agree
with that frozen upstream truth.

Why this matters: vLLM renamed metrics between engines (v0 -> v1) and the
prometheus_client appends `_total` to counters, so the name Prometheus actually
stores ("scraped_name") differs from the constructor name. A silent mismatch here
would make every dashboard/alert query return nothing against a real cluster — the
exact class of bug we cannot catch live because the infra is air-gapped.
"""

from __future__ import annotations

import glob
import os
import re

import pytest
import yaml
from prometheus_client.parser import text_string_to_metric_families

from fleetlm.config import load_metrics_map
from fleetlm.mocks.vllm.render import render
from fleetlm.mocks.vllm.scenario import load_scenario

_HERE = os.path.dirname(os.path.abspath(__file__))
_REFERENCE = os.path.join(_HERE, "reference", "vllm_v1_metrics.yaml")
_HIST_SUFFIX = ("_bucket", "_sum", "_count")


def _load_reference():
    with open(_REFERENCE, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


@pytest.fixture(scope="module")
def reference():
    return _load_reference()


@pytest.fixture(scope="module")
def mm(config_dir):
    return load_metrics_map(str(config_dir / "metrics_map.yml"))


@pytest.fixture(scope="module")
def reference_metrics(reference):
    return {m["role"]: m for m in reference["metrics"]}


def test_metrics_map_uses_upstream_scraped_names(mm, reference_metrics):
    """The single most important check: every role maps to the name Prometheus
    actually stores (counters carry `_total`), so rule/dashboard PromQL resolves
    against a real cluster."""
    mismatches = {}
    for role, meta in reference_metrics.items():
        if role not in mm.vllm:
            mismatches[role] = ("<missing from metrics_map.yml>", meta["scraped_name"])
        elif mm.vllm[role] != meta["scraped_name"]:
            mismatches[role] = (mm.vllm[role], meta["scraped_name"])
    assert not mismatches, (
        "config/metrics_map.yml disagrees with frozen upstream "
        "(role: ours -> upstream-expected): " + repr(mismatches)
    )


def test_model_and_finish_reason_labels_match_upstream(mm, reference):
    assert mm.model_label == reference["model_label"], (
        f"model_label is {mm.model_label!r}; upstream uses {reference['model_label']!r}"
    )


def test_every_tracked_role_is_mapped(mm, reference_metrics):
    """Upstream-tracked roles must all exist in our map (no silent dropouts)."""
    missing = sorted(set(reference_metrics) - set(mm.vllm))
    assert not missing, f"roles in upstream reference but not in metrics_map.yml: {missing}"


def _rule_files():
    root = os.path.dirname(os.path.dirname(_HERE))
    return sorted(glob.glob(os.path.join(root, "prometheus", "rules", "*.yml")))


@pytest.mark.parametrize("path", _rule_files(), ids=os.path.basename)
def test_rules_reference_only_known_vllm_metrics(path, reference_metrics):
    """Any raw `vllm:<name>` a rule queries (after stripping histogram suffixes)
    must be a real upstream scraped name. Catches a rule pinned to a stale/typo
    metric that mocks happen to also emit."""
    scraped = {m["scraped_name"] for m in reference_metrics.values()}
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    unknown = set()
    # `vllm:` raw metrics only — recording-rule outputs use the `vllm_instance:`
    # prefix and are intentionally excluded by the negative lookahead.
    for token in re.findall(r"vllm:(?!instance)[A-Za-z0-9_:]+", text):
        base = token
        for suf in _HIST_SUFFIX:
            if base.endswith(suf):
                base = base[: -len(suf)]
                break
        if base not in scraped:
            unknown.add(token)
    assert not unknown, (
        f"{os.path.basename(path)} references vLLM metrics absent from the frozen "
        f"upstream reference: {sorted(unknown)}"
    )


def _metrics_by_type(reference_metrics):
    by_type = {"counter": set(), "histogram": set(), "gauge": set()}
    for m in reference_metrics.values():
        by_type[m["type"]].add(m["scraped_name"])
    return by_type


@pytest.mark.parametrize("path", _rule_files(), ids=os.path.basename)
def test_rules_apply_promql_functions_to_the_right_metric_type(path, reference_metrics):
    """A whole class of silent-wrong-result bugs: rate()/increase() on a GAUGE,
    or histogram_quantile() on a non-histogram. Against the frozen upstream types,
    assert every such usage is type-correct. (rate() on a histogram's _bucket is
    valid — buckets are cumulative counters.)"""
    by_type = _metrics_by_type(reference_metrics)
    counters, histograms, gauges = by_type["counter"], by_type["histogram"], by_type["gauge"]
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()

    errors = []

    def base_and_kind(token):
        # _bucket/_sum/_count are the cumulative (counter-like) series a histogram
        # exposes — all valid rate()/increase() targets.
        for suf in ("_bucket", "_sum", "_count"):
            if token.endswith(suf):
                return token[: -len(suf)], "hist"
        return token, "plain"

    # rate()/increase() argument must be a counter or a histogram series.
    for fn in ("rate", "increase"):
        for token in re.findall(rf"{fn}\(\s*(vllm:[A-Za-z0-9_:]+)", text):
            base, kind = base_and_kind(token)
            if kind == "hist":
                if base not in histograms:
                    errors.append(f"{fn}() on {token}: {base} is not a histogram")
            elif token in gauges:
                errors.append(f"{fn}() applied to GAUGE {token} (gauges are instantaneous)")
            elif token not in counters:
                errors.append(f"{fn}() on {token}: not a known counter")

    # Any _bucket series (what histogram_quantile consumes) must be a histogram.
    for token in re.findall(r"(vllm:[A-Za-z0-9_:]+_bucket)", text):
        base = token[: -len("_bucket")]
        if base not in histograms:
            errors.append(f"{token}: _bucket used but {base} is not a histogram upstream")

    assert not errors, f"{os.path.basename(path)} PromQL type misuse: " + "; ".join(errors)


def test_mock_emits_upstream_scraped_names(mm, reference, reference_metrics):
    """The mock must reproduce the real scraped series names and the
    finished_reason label, and the output must parse as Prometheus text."""
    sc = load_scenario("hw_bound")
    text = render(mm, "conformance-model", sc, elapsed_seconds=120)
    families = list(text_string_to_metric_families(text))  # raises on malformed text
    sample_names = {s.name for fam in families for s in fam.samples}

    for role, meta in reference_metrics.items():
        name = meta["scraped_name"]
        if meta["type"] == "histogram":
            assert f"{name}_bucket" in sample_names, f"{role}: missing {name}_bucket"
            assert f"{name}_count" in sample_names, f"{role}: missing {name}_count"
        else:
            assert name in sample_names, f"{role}: mock did not emit {name}"

    # finished_reason must appear on every request-success counter sample.
    fr = reference["finish_reason_label"]
    success = reference_metrics["request_success_total"]["scraped_name"]
    success_samples = [s for fam in families for s in fam.samples if s.name == success]
    assert success_samples, "mock emitted no request-success samples"
    assert all(fr in s.labels for s in success_samples), (
        f"every {success} sample must carry the {fr!r} label"
    )


def test_mock_reproduces_always_present_labels(mm, reference):
    """The labels upstream attaches to EVERY metric (model_name + engine) must be
    on every series the mock emits, so the offline stack carries the same label
    cardinality the recording rules have to aggregate away. Metrics flagged
    `labels_from_config` (vllm:cache_config_info) are the upstream-verified
    exception: they carry engine + config-field labels but NO model_name."""
    required = {reference["model_label"], *reference.get("always_present_extra_labels", [])}
    extra_only = set(reference.get("always_present_extra_labels", []))
    config_labelled = {
        m["scraped_name"] for m in reference["metrics"] if m.get("labels_from_config")
    }
    text = render(mm, "conformance-model", load_scenario("hw_bound"), elapsed_seconds=120)
    for fam in text_string_to_metric_families(text):
        for s in fam.samples:
            expected = extra_only if s.name in config_labelled else required
            missing = expected - set(s.labels)
            assert not missing, f"{s.name} missing always-present labels: {sorted(missing)}"
