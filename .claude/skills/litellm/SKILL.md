---
name: litellm
description: Ground-truth LiteLLM Postgres schema from the real upstream source (BerriAI/litellm schema.prisma) and verify that this repo's accounting-exporter SQL, the dev seed, the join, and the anonymisation/label set match it exactly. Use whenever you touch src/fleetlm/accounting/*, mocks/seed_litellm/init.sql, or need to confirm a LiteLLM table/column name or PII concern.
---

# LiteLLM upstream conformance

The accounting exporter reads LiteLLM's Postgres **read-only**, but we can't reach
that DB from dev (air-gapped — see CLAUDE.md). So "does this column exist / is it
named this?" is answered by reading LiteLLM's own schema on GitHub, freezing it,
and asserting our SQL matches with offline tests.

**The trap this skill exists to catch:** LiteLLM defines its tables in Prisma with
**quoted, case-preserving** identifiers (`"startTime"`, `"LiteLLM_SpendLogs"`),
and the schema evolves (columns like `team_id` were added over time; others get
renamed). A column our SQL names that upstream renamed/removed becomes a 500 at
scrape time — invisible until prod. We also must never let a PII / high-cardinality
column (`end_user`, `requester_ip_address`, raw `api_key`) become a metric label
(KVKK first). Never guess a column name from memory; read it from source.

## Authoritative source

- `schema.prisma` at the repo root of **BerriAI/litellm**.
  Raw: `https://raw.githubusercontent.com/BerriAI/litellm/<ref>/schema.prisma`
  Pin `<ref>` to a tag/commit; record it in the fixture header. Default `main`.

We care about exactly two models:
- `model LiteLLM_SpendLogs` — one row per request; `api_key` holds the **hashed**
  virtual key; tokens/spend/`startTime` live here; `end_user` is PII.
- `model LiteLLM_VerificationToken` — `token` (PK) is the **hashed** key;
  `key_alias` is the human label we resolve to.

Prisma → Postgres: a `model Foo` becomes table `"Foo"`; each field becomes a
column with its exact name. That is why the exporter SQL double-quotes every
identifier — unquoted, Postgres would lower-case `startTime` and the query fails.

## The join (don't get this backwards)

`LiteLLM_SpendLogs.api_key` == `LiteLLM_VerificationToken.token`. **Both sides are
the hashed key**, so the raw key never appears and `key_alias` resolves. If no
alias exists, anonymise to a truncated hash (see `accounting/anonymize.py`) —
never the raw value.

## The frozen reference

`tests/conformance/reference/litellm_schema.yaml`, written by this skill, records
each table's columns+types, the `exporter_requires` column list, the `join`, and
`forbidden_metric_labels`. The conformance tests read only this file.

## Workflow

### A. Verify (offline, no network) — first, and after any change
```bash
.venv/bin/python -m pytest tests/conformance/test_litellm_schema_conformance.py -v
```
Proves: every column the SQL reads exists upstream; the seed defines those
columns; the join is on the hashed-key columns; no forbidden PII column is a
label. Green = our code matches the last-known upstream schema.

### B. Refresh from upstream (online) — when checking for drift or a new version
1. WebFetch `schema.prisma` at a pinned `<ref>`.
2. Extract the full field list (name + type, `?` = optional) for both models.
3. Update `tests/conformance/reference/litellm_schema.yaml` (header ref + date,
   `tables`, and — only if our SQL needs to change — `exporter_requires`).
4. Re-run step A. If it fails, upstream drifted: fix the SQL
   (`accounting/repository.py`) and the seed (`mocks/seed_litellm/init.sql`),
   not the test. The SQL is the single place that touches the schema.

### C. Every file you look at gets a test
If you touch a file that encodes a LiteLLM column, table, the join, or the label
set (`repository.py`, `collector.py`, `anonymize.py`, `init.sql`), ensure a
conformance assertion covers it:
- new column the SQL reads → add it to `exporter_requires` (and the table's
  `columns`) so `test_exporter_sql_columns_are_real` and
  `test_exporter_required_columns_exist_upstream` cover it;
- new seed column → `test_seed_columns_are_real_upstream_columns` already guards
  it; make sure it's a real upstream column;
- new/changed metric label → keep PII out and assert it in
  `tests/unit/test_accounting.py` (no raw key, no `end_user`).
The integration test (`tests/integration/test_accounting_integration.py`) is the
only place the real SQL runs against Postgres; keep its seed expectations in sync.
No accounting change ships without a test that fails before and passes after.

## Reporting

State the pinned `<ref>` you read, then list each discrepancy as
`table.column: ours=<x> upstream=<y>`, the impact (which metric breaks or which
PII could leak), and the one-line fix. "Conformant at <ref>" is a valid result.
