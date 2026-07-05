"""KVKK guard for the SQL (Postgres) analytics dashboards.

The SpendLogs SQL dashboards query the raw per-request table, which contains PII /
high-cardinality columns (end_user, requester_ip_address) and the hashed key
(api_key). This test enforces — offline, every `make validate` — that those
dashboards never SELECT a PII column for display and never surface the key,
mirroring the live-metric forbidden-label guard
(tests/conformance/test_litellm_schema_conformance.py::test_no_forbidden_pii_label_in_collector).
"""

from __future__ import annotations

import glob
import json
import os
import re

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))

# These columns must NEVER appear in an SQL dashboard at all.
_BANNED_ANYWHERE = ("end_user", "requester_ip_address")


def _postgres_sql(dash):
    """Yield every SQL string from panels and template vars.

    Deliberately keyed on the presence of `rawSql`, NOT on the panel's
    datasource type: a mixed-datasource panel carries its postgres targets
    under a `-- Mixed --` panel datasource, and SQL that escaped this guard
    would be SQL that can SELECT PII unchecked.
    """
    for panel in dash.get("panels", []):
        for t in panel.get("targets", []):
            if isinstance(t, dict) and t.get("rawSql"):
                yield t["rawSql"]
    for var in dash.get("templating", {}).get("list", []):
        ds = var.get("datasource") or {}
        if isinstance(ds, dict) and ds.get("type") == "postgres":
            q = var.get("query")
            if isinstance(q, str) and q:
                yield q


def _sql_dashboards():
    out = []
    for path in glob.glob(os.path.join(_ROOT, "grafana", "dashboards", "**", "*.json"), recursive=True):
        with open(path, "r", encoding="utf-8") as fh:
            dash = json.load(fh)
        if any(True for _ in _postgres_sql(dash)):
            out.append(path)
    return out


@pytest.mark.parametrize("path", _sql_dashboards(), ids=lambda p: os.path.basename(p))
def test_sql_dashboard_excludes_pii(path):
    with open(path, "r", encoding="utf-8") as fh:
        dash = json.load(fh)
    for sql in _postgres_sql(dash):
        low = sql.lower()
        for banned in _BANNED_ANYWHERE:
            assert banned not in low, f"{os.path.basename(path)}: PII column '{banned}' appears in SQL"
        # api_key may only be used in a JOIN (v."token" = s."api_key"); it must
        # never be SELECTed for display (no alias / projection of the raw key).
        assert not re.search(r'"api_key"\s+as\b', low), (
            f"{os.path.basename(path)}: raw api_key is aliased for display"
        )
