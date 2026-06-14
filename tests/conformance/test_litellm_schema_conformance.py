"""Conformance: our LiteLLM-facing code vs the FROZEN upstream Prisma schema.

Offline half of the `litellm` skill. The skill (run deliberately, with network)
refreshes tests/conformance/reference/litellm_schema.yaml from BerriAI/litellm's
schema.prisma; THIS file then proves — every `make validate`, no network — that:

  * every column the exporter SQL touches still exists upstream,
  * the dev seed (mocks/seed_litellm/init.sql) defines those columns, so the
    integration test stays representative,
  * the SpendLogs<->VerificationToken join is on the hashed-key columns, and
  * no PII / high-cardinality column ever becomes a live metric label (KVKK).

We cannot run against the real LiteLLM Postgres (air-gapped), so an upstream
column rename would otherwise only surface as a 500 at scrape time in prod.
"""

from __future__ import annotations

import os
import re

import pytest
import yaml

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
_REFERENCE = os.path.join(_HERE, "reference", "litellm_schema.yaml")
_SEED = os.path.join(_ROOT, "mocks", "seed_litellm", "init.sql")


@pytest.fixture(scope="module")
def reference():
    with open(_REFERENCE, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def test_exporter_required_columns_exist_upstream(reference):
    """Every column the SQL relies on must still exist in the upstream schema."""
    missing = {}
    for table, cols in reference["exporter_requires"].items():
        upstream = set(reference["tables"][table]["columns"])
        gone = [c for c in cols if c not in upstream]
        if gone:
            missing[table] = gone
    assert not missing, f"exporter requires columns absent from upstream schema: {missing}"


def _sql_column_refs(sql_text):
    """Map every `alias."col"` reference in the SQL to its upstream table, using
    the `"Table" alias` declarations in FROM/JOIN clauses."""
    alias_to_table = dict(re.findall(r'"(LiteLLM_\w+)"\s+(\w+)\b', sql_text))
    alias_to_table = {alias: table for table, alias in alias_to_table.items()}
    refs = {}  # table -> set(columns)
    for alias, col in re.findall(r'\b(\w+)\."(\w+)"', sql_text):
        table = alias_to_table.get(alias)
        if table:
            refs.setdefault(table, set()).add(col)
    return refs


def test_exporter_sql_columns_are_real(reference):
    """Parse the actual SQL and verify every quoted column it reads exists in the
    upstream table it is aliased to — catches a typo or a stale column name."""
    from fleetlm.accounting import repository

    sql_text = ""
    with open(repository.__file__, "r", encoding="utf-8") as fh:
        sql_text = fh.read()

    refs = _sql_column_refs(sql_text)
    assert refs.get("LiteLLM_SpendLogs"), "SQL parser found no SpendLogs columns"
    assert refs.get("LiteLLM_VerificationToken"), "SQL parser found no VerificationToken columns"

    bad = {}
    for table, cols in refs.items():
        upstream = set(reference["tables"][table]["columns"])
        unknown = sorted(cols - upstream)
        if unknown:
            bad[table] = unknown
    assert not bad, f"exporter SQL references columns not in upstream schema: {bad}"


def test_exporter_join_is_on_hashed_key_columns(reference):
    """The join must be SpendLogs.api_key == VerificationToken.token; both are the
    HASHED key, so the raw key never leaks and key_alias resolves correctly."""
    from fleetlm.accounting import repository

    with open(repository.__file__, "r", encoding="utf-8") as fh:
        text = fh.read()
    on_clause = re.search(r"\bON\b(.+)", text)
    assert on_clause, "could not locate the JOIN ... ON clause in the SQL"
    clause = on_clause.group(1)

    left_table, left_col = reference["join"]["left"].split(".")
    right_table, right_col = reference["join"]["right"].split(".")
    # The clause should mention both join columns by name.
    assert f'"{left_col}"' in clause, f"join clause missing {left_col!r}: {clause!r}"
    assert f'"{right_col}"' in clause, f"join clause missing {right_col!r}: {clause!r}"


def _seed_table_columns():
    with open(_SEED, "r", encoding="utf-8") as fh:
        sql = fh.read()
    out = {}
    for m in re.finditer(
        r'CREATE TABLE IF NOT EXISTS "(LiteLLM_\w+)"\s*\((.*?)\);', sql, re.DOTALL
    ):
        table, body = m.group(1), m.group(2)
        out[table] = set(re.findall(r'"(\w+)"\s+[A-Z]', body))
    return out


def test_seed_defines_required_columns(reference):
    """The dev seed must define at least the columns the exporter reads, so the
    integration test exercises the real query shape."""
    seed = _seed_table_columns()
    assert set(seed) == set(reference["exporter_requires"]), (
        f"seed defines tables {sorted(seed)}; expected {sorted(reference['exporter_requires'])}"
    )
    missing = {}
    for table, cols in reference["exporter_requires"].items():
        gone = [c for c in cols if c not in seed.get(table, set())]
        if gone:
            missing[table] = gone
    assert not missing, f"seed init.sql is missing required columns: {missing}"


def test_starttime_casing_is_exact(reference):
    """`startTime` is camelCase upstream and Prisma quotes it, so Postgres stores
    it case-sensitively. An unquoted or lower-cased reference is the single most
    prod-fatal typo (silent 500 at scrape) and can't be caught live — guard it."""
    from fleetlm.accounting import repository

    with open(repository.__file__, "r", encoding="utf-8") as fh:
        sql_text = fh.read()
    upstream = set(reference["tables"]["LiteLLM_SpendLogs"]["columns"])
    assert "startTime" in upstream  # sanity: fixture really uses camelCase
    assert '"startTime"' in sql_text, "SQL must reference the quoted camelCase \"startTime\""
    assert '"starttime"' not in sql_text, "lower-cased \"starttime\" would 500 against Postgres"


def test_window_query_is_time_filtered(reference):
    """The recent-activity window must filter by startTime (not subtract counters),
    or litellm_*_window would silently equal the all-time totals."""
    from fleetlm.accounting import repository

    with open(repository.__file__, "r", encoding="utf-8") as fh:
        sql_text = fh.read()
    assert "fetch_window" in sql_text
    # The window predicate references startTime and bounds it by an interval.
    assert '"startTime"' in sql_text and "make_interval" in sql_text, (
        "fetch_window must bound results by startTime over an interval"
    )


def test_sql_sums_only_numeric_columns(reference):
    """SUM()/numeric aggregation must target Int/Float columns. SUM on a String
    (e.g. a renamed/misused column) would error or coerce against real Postgres."""
    from fleetlm.accounting import repository

    with open(repository.__file__, "r", encoding="utf-8") as fh:
        sql_text = fh.read()
    cols = reference["tables"]["LiteLLM_SpendLogs"]["columns"]
    numeric_prefixes = ("Int", "Float", "BigInt", "Decimal")
    summed = re.findall(r'SUM\(\s*\w+\."(\w+)"', sql_text)
    assert summed, "expected to find SUM() aggregates in the SQL (regex guard)"
    non_numeric = [
        f'SUM("{c}") -> upstream type {cols.get(c)!r}'
        for c in summed
        if not str(cols.get(c, "")).startswith(numeric_prefixes)
    ]
    assert not non_numeric, f"SUM applied to non-numeric column(s): {non_numeric}"


def test_no_forbidden_pii_label_in_collector(reference):
    """The live label set must exclude every PII / high-cardinality column."""
    from fleetlm.accounting.collector import _LABELS

    forbidden = set(reference["forbidden_metric_labels"])
    leaked = forbidden & set(_LABELS)
    assert not leaked, f"collector label set leaks forbidden columns: {sorted(leaked)}"


def test_seed_columns_are_real_upstream_columns(reference):
    """A column the seed invents that upstream doesn't have would make the seed a
    poor stand-in. Allow the PK/required extras, but every seed column must be a
    real upstream column."""
    seed = _seed_table_columns()
    bad = {}
    for table, cols in seed.items():
        upstream = set(reference["tables"][table]["columns"])
        unknown = sorted(cols - upstream)
        if unknown:
            bad[table] = unknown
    assert not bad, f"seed defines columns not present upstream: {bad}"
