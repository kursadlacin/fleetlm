"""Dashboard <-> metric catalog guard.

Every project metric a dashboard references (anything with a vllm:, vllm_instance:
or DCGM_ prefix) MUST exist either as a canonical metric in config/metrics_map.yml
or as a recording-rule output in prometheus/rules/*.yml. This catches typos and
drift between dashboards and the rules/mocks WITHOUT a running Grafana.

Builtins, label names, and `up`/job filters don't carry those prefixes, so they
are naturally ignored.
"""

from __future__ import annotations

import glob
import json
import os
import re

import pytest
import yaml

from fleetlm.config import load_metrics_map

# Tokens that look like one of OUR metrics (raw vLLM/DCGM + recording-rule
# outputs + accounting exporter). Longer/more-specific prefixes first.
_METRIC_RE = re.compile(
    r"(?:vllm_instance:|vllm:|bottleneck:|capacity:|model:|DCGM_|litellm_)[A-Za-z0-9_:]*"
)
_HIST_SUFFIX = ("_bucket", "_sum", "_count")


def _repo_root():
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _known_metric_names():
    root = _repo_root()
    mm = load_metrics_map(os.path.join(root, "config", "metrics_map.yml"))
    known = set(mm.canonical_metric_names())
    # Accounting exporter metrics (defined alongside the collector).
    from fleetlm.accounting.collector import EXPORTER_METRIC_NAMES

    known.update(EXPORTER_METRIC_NAMES)
    # Recording-rule outputs.
    for path in glob.glob(os.path.join(root, "prometheus", "rules", "*.yml")):
        with open(path, "r", encoding="utf-8") as fh:
            doc = yaml.safe_load(fh) or {}
        for group in doc.get("groups", []):
            for rule in group.get("rules", []):
                if "record" in rule:
                    known.add(rule["record"])
    return known


def _is_prometheus_ds(ds):
    """A datasource value means Prometheus if its type is prometheus or unset
    (the default). SQL (postgres) datasources are skipped — they're validated by
    the SQL PII guard instead."""
    if isinstance(ds, dict):
        return ds.get("type") in (None, "prometheus")
    return True


def _exprs_in_dashboard(dash):
    """Yield every PromQL expression string used by Prometheus panels/vars.

    The datasource is resolved per-TARGET first, falling back to the panel:
    in a mixed-datasource panel the panel-level type is "datasource"
    (`-- Mixed --`) and each target pins its own — those Prometheus exprs
    must not escape the catalog check."""
    for panel in dash.get("panels", []):
        for target in panel.get("targets", []):
            if not (isinstance(target, dict) and target.get("expr")):
                continue
            ds = target.get("datasource") or panel.get("datasource")
            if _is_prometheus_ds(ds):
                yield target["expr"]
    for var in dash.get("templating", {}).get("list", []):
        if not _is_prometheus_ds(var.get("datasource")):
            continue
        q = var.get("query")
        if isinstance(q, str) and q:
            yield q


def _dashboard_files():
    root = _repo_root()
    return sorted(glob.glob(os.path.join(root, "grafana", "dashboards", "**", "*.json"), recursive=True))


def _strip_suffix(name):
    for suf in _HIST_SUFFIX:
        if name.endswith(suf):
            return name[: -len(suf)]
    return name


@pytest.mark.parametrize("path", _dashboard_files(), ids=lambda p: os.path.relpath(p, _repo_root()))
def test_dashboard_metrics_exist_in_catalog(path):
    known = _known_metric_names()
    with open(path, "r", encoding="utf-8") as fh:
        dash = json.load(fh)  # also asserts the JSON is valid

    unknown = set()
    for expr in _exprs_in_dashboard(dash):
        for token in _METRIC_RE.findall(expr):
            if _strip_suffix(token) not in known and token not in known:
                unknown.add(token)

    assert not unknown, (
        f"{os.path.basename(path)} references metrics not in the catalog "
        f"(metrics_map.yml or recording rules): {sorted(unknown)}"
    )


def test_there_is_at_least_one_dashboard():
    assert _dashboard_files(), "no dashboards found under grafana/dashboards/"
