---
name: vllm
description: Ground-truth vLLM Prometheus metrics from the real upstream source (vllm-project/vllm) and verify that this repo's metric names, labels, recording/alert rules, and the vLLM mock match it exactly. Use whenever you touch config/metrics_map.yml, prometheus/rules/*, the vLLM mock, any vLLM dashboard, or need to confirm a vLLM metric name/label/type is correct.
---

# vLLM upstream conformance

We cannot scrape a real vLLM here — the fleet is air-gapped and unreachable from
dev (see CLAUDE.md). So "is this metric name right?" is answered the only way it
can be: by reading vLLM's own source on GitHub, freezing that truth into a
reference file, and asserting our code matches it with offline tests.

**The trap this skill exists to catch:** vLLM renamed metrics between its v0 and
v1 engines, and `prometheus_client` appends `_total` to counters — so the name in
vLLM's source is **not** the name Prometheus scrapes. A query against the wrong
name silently returns nothing, and we'd only discover it in production. Never
guess a vLLM metric name from memory; read it from source via this skill.

## Authoritative sources

The current fleet runs **vLLM v1**. Read names from, in priority order:

1. `vllm/v1/metrics/loggers.py` — the `PrometheusStatLogger`; every
   `Gauge/Counter/Histogram(name="vllm:...")` is defined here with its labels.
2. `vllm/v1/metrics/stats.py` — backing stats (label values, finish reasons).
3. v0 cross-check (for the relabel/migration notes only):
   `vllm/engine/metrics.py` at a v0 tag (e.g. `v0.6.0`).
4. Docs sanity check: `docs.vllm.ai` metrics page.

Fetch raw source with WebFetch, e.g.:
`https://raw.githubusercontent.com/vllm-project/vllm/<ref>/vllm/v1/metrics/loggers.py`
Pin `<ref>` to a tag/commit and record it in the fixture header. Default `main`.

## registered name vs scraped name (memorize this)

| vLLM type | source `name=` | what Prometheus stores (use in PromQL) |
| --- | --- | --- |
| Gauge | `vllm:num_requests_running` | `vllm:num_requests_running` |
| Counter | `vllm:prompt_tokens` | `vllm:prompt_tokens_total` (← `_total` added) |
| Histogram | `vllm:e2e_request_latency_seconds` | `..._bucket` / `..._sum` / `..._count` |

`config/metrics_map.yml` MUST hold the **scraped** name for every role. Every
metric in v1 also carries an `engine` label in addition to `model_name`; our
recording rules must aggregate both away (`... by (vllm_instance, model)`).

**Exception — config-info gauges.** `vllm:cache_config_info` (value-1 gauge) gets
its labels from `CacheConfig.metrics_info()` — every config field as a string
(`block_size`, `num_gpu_blocks`, ...) plus `engine`, and **NO `model_name`**.
Mark such metrics `labels_from_config: true` in the reference so the
always-present-labels checks (conformance + `tests/unit/test_vllm_mock.py`)
exempt them; per-instance slicing comes from the `vllm_instance`/`model` target
labels instead.

## The frozen reference

`tests/conformance/reference/vllm_v1_metrics.yaml` is the single source of truth,
written by this skill. For each role it records `registered_name`, `scraped_name`,
`type`, and any `v0_name`. The conformance tests read only this file, so the
offline gate stays deterministic.

## Workflow

### A. Verify (offline, no network) — do this first and after any change
```bash
.venv/bin/python -m pytest tests/conformance/test_vllm_metrics_conformance.py -v
```
This proves `metrics_map.yml`, every `prometheus/rules/*.yml`, and the mock agree
with the frozen reference. Green = our code matches the last-known upstream truth.

### B. Refresh from upstream (online) — when checking for drift or a new version
1. WebFetch the authoritative source(s) above at a pinned `<ref>`.
2. For each role we track, extract the source `name=` and its type; compute the
   **scraped** name (apply the `_total` / histogram rules); note the labels.
3. Update `tests/conformance/reference/vllm_v1_metrics.yaml` (and its header:
   ref + today's date). Add any newly relevant metric as a new role.
4. Re-run step A. If it now fails, upstream drifted from our code — fix the code
   (`config/metrics_map.yml`, rules, mock), not the test, and report the diff as
   "ours → upstream-expected".

### C. Every file you look at gets a test
If you touch or add a file that encodes a vLLM metric name, label, or type
(`metrics_map.yml`, a rule, the mock, a dashboard), make sure a conformance
assertion covers it before you finish:
- new metric/role → add it to the reference YAML (a new role) so the existing
  parametrized checks cover it automatically;
- new rule referencing `vllm:<name>` → `test_rules_reference_only_known_vllm_metrics`
  already guards it; confirm the name is in the reference;
- new label dependency (e.g. a rule that groups by a raw vLLM label) → add a
  promtool case in `tests/rules/` whose input series carry the real vLLM labels
  (`model_name` AND `engine`) to prove the rule collapses them.
No vLLM-facing change ships without a test that fails before and passes after.

## Reporting

State the pinned `<ref>` you read, then list each discrepancy as
`role: ours=<x> upstream=<y> (scraped)`, the user-visible impact (which
dashboard/alert breaks), and the one-line fix. If everything matches, say so and
name the ref — "conformant" is a real, useful result here.
