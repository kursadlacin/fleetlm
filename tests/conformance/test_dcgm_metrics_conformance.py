"""Conformance: our DCGM-facing code vs the FROZEN NVIDIA dcgm-exporter fields.

The GPU<->model bridge and the bottleneck verdict's tensor signal hinge on these
exact field names, and the VRAM panels hinge on the UNIT (DCGM reports framebuffer
memory in MiB, not bytes). Checked offline against
tests/conformance/reference/dcgm_metrics.yaml.
"""

from __future__ import annotations

import glob
import os
import re

import pytest
import yaml
from prometheus_client.parser import text_string_to_metric_families

from fleetlm.config import load_metrics_map
from fleetlm.mocks.dcgm.render import render as dcgm_render
from fleetlm.mocks.dcgm.scenario import load_dcgm_scenario

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
_REFERENCE = os.path.join(_HERE, "reference", "dcgm_metrics.yaml")


@pytest.fixture(scope="module")
def reference():
    with open(_REFERENCE, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


@pytest.fixture(scope="module")
def mm(config_dir):
    return load_metrics_map(str(config_dir / "metrics_map.yml"))


def test_metrics_map_dcgm_names_match_upstream(mm, reference):
    mismatches = {}
    for m in reference["metrics"]:
        role, name = m["role"], m["name"]
        if mm.dcgm.get(role) != name:
            mismatches[role] = (mm.dcgm.get(role), name)
    assert not mismatches, f"metrics_map.yml dcgm names disagree with upstream: {mismatches}"


def test_mock_emits_all_dcgm_fields(mm, reference):
    text = dcgm_render(mm, load_dcgm_scenario("dcgm_dev_fleet"))
    names = {s.name for fam in text_string_to_metric_families(text) for s in fam.samples}
    missing = [m["name"] for m in reference["metrics"] if m["name"] not in names]
    assert not missing, f"DCGM mock did not emit: {missing}"


def test_bytes_named_rules_convert_from_mib(reference):
    """DCGM framebuffer fields are MiB. Any recording rule that exposes them under
    a `*_bytes` name MUST multiply by 1024*1024, or the Grafana 'bytes' unit is
    wrong by 2^20 (this is the bug this whole fixture exists to prevent)."""
    mib_fields = {m["name"] for m in reference["metrics"] if m.get("unit") == "mib"}
    factor = reference["mib_to_bytes_factor"]
    accepted = {str(factor), "1024 * 1024", "1024*1024"}

    offenders = []
    for path in glob.glob(os.path.join(_ROOT, "prometheus", "rules", "*.yml")):
        with open(path, "r", encoding="utf-8") as fh:
            doc = yaml.safe_load(fh) or {}
        for group in doc.get("groups", []):
            for rule in group.get("rules", []):
                name = rule.get("record", "")
                expr = str(rule.get("expr", ""))
                # `_bytes` may sit mid-name (e.g. model:vram_used_bytes:sum).
                if "_bytes" in name and any(f in expr for f in mib_fields):
                    if not any(tok in expr for tok in accepted):
                        offenders.append(f"{name}: derives from MiB field but no *1024*1024")
    assert not offenders, "MiB->bytes conversion missing: " + "; ".join(offenders)
