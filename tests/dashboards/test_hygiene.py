"""Structural hygiene for every Grafana dashboard.

The catalog test checks that referenced METRICS exist; this checks the dashboard
STRUCTURE is sound — catching the copy-paste class of bugs (duplicate panel ids,
a panel with no datasource, an empty query) that would render a broken or blank
panel against a real Grafana, with no Grafana running.
"""

from __future__ import annotations

import glob
import json
import os

import pytest

# Panel types that are layout/markup, not data panels.
_NON_DATA = {"row", "text"}


def _repo_root():
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _dashboard_files():
    root = _repo_root()
    return sorted(glob.glob(os.path.join(root, "grafana", "dashboards", "**", "*.json"), recursive=True))


def _all_panels(dash):
    """Flatten top-level panels and any nested (collapsed-row) panels."""
    out = []
    for p in dash.get("panels", []):
        out.append(p)
        out.extend(p.get("panels", []) or [])
    return out


def _query(target):
    return (target.get("expr") or target.get("rawSql") or "").strip()


@pytest.mark.parametrize("path", _dashboard_files(), ids=lambda p: os.path.basename(p))
def test_dashboard_has_uid_and_title(path):
    with open(path, "r", encoding="utf-8") as fh:
        dash = json.load(fh)
    assert dash.get("uid"), f"{os.path.basename(path)}: missing uid"
    assert dash.get("title"), f"{os.path.basename(path)}: missing title"


@pytest.mark.parametrize("path", _dashboard_files(), ids=lambda p: os.path.basename(p))
def test_panel_ids_are_unique(path):
    with open(path, "r", encoding="utf-8") as fh:
        dash = json.load(fh)
    ids = [p["id"] for p in _all_panels(dash) if "id" in p]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    assert not dupes, f"{os.path.basename(path)}: duplicate panel ids {dupes}"


@pytest.mark.parametrize("path", _dashboard_files(), ids=lambda p: os.path.basename(p))
def test_data_panels_have_datasource_and_a_query(path):
    with open(path, "r", encoding="utf-8") as fh:
        dash = json.load(fh)
    problems = []
    for p in _all_panels(dash):
        if p.get("type") in _NON_DATA:
            continue
        title = p.get("title", p.get("id"))
        if not p.get("datasource"):
            problems.append(f"panel {title!r}: no datasource")
        targets = p.get("targets") or []
        if not targets:
            problems.append(f"panel {title!r}: no targets")
            continue
        if not any(_query(t) for t in targets):
            problems.append(f"panel {title!r}: all targets have an empty query")
    assert not problems, f"{os.path.basename(path)}: " + "; ".join(problems)


@pytest.mark.parametrize("path", _dashboard_files(), ids=lambda p: os.path.basename(p))
def test_mixed_panels_pin_a_datasource_on_every_target(path):
    """In a `-- Mixed --` panel the panel-level datasource is just a marker;
    a target without its own datasource renders as 'no data' in Grafana AND
    escapes the per-target routing in the catalog/PII guards."""
    with open(path, "r", encoding="utf-8") as fh:
        dash = json.load(fh)
    problems = []
    for p in _all_panels(dash):
        ds = p.get("datasource") or {}
        if not (isinstance(ds, dict) and ds.get("type") == "datasource"):
            continue  # not a mixed panel
        title = p.get("title", p.get("id"))
        for t in p.get("targets", []) or []:
            if not (isinstance(t, dict) and t.get("datasource")):
                problems.append(f"panel {title!r}: target {t.get('refId', '?')} has no datasource")
    assert not problems, f"{os.path.basename(path)}: " + "; ".join(problems)


@pytest.mark.parametrize("path", _dashboard_files(), ids=lambda p: os.path.basename(p))
def test_template_vars_have_names(path):
    with open(path, "r", encoding="utf-8") as fh:
        dash = json.load(fh)
    for var in dash.get("templating", {}).get("list", []):
        assert var.get("name"), f"{os.path.basename(path)}: a template var has no name"


def test_dashboard_uids_are_globally_unique():
    """Two dashboards sharing a uid would overwrite each other on provisioning."""
    uids = {}
    for path in _dashboard_files():
        with open(path, "r", encoding="utf-8") as fh:
            uid = json.load(fh).get("uid")
        uids.setdefault(uid, []).append(os.path.basename(path))
    clashes = {u: f for u, f in uids.items() if len(f) > 1}
    assert not clashes, f"dashboards share uids: {clashes}"
