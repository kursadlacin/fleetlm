---
name: llmd
description: Ground-truth llm-d's saturation/fullness math from the real upstream source (llm-d/llm-d-inference-scheduler) and verify that this repo's capacity/admission rules copy it exactly. Use whenever you touch prometheus/rules/capacity.yml, the capacity-admission dashboard, tests/conformance/reference/llmd_scheduler.yaml, or need to confirm what llm-d scrapes/computes.
---

# llm-d upstream conformance

The capacity/fullness signal (`prometheus/rules/capacity.yml`, M9) claims its
core is a **faithful copy of llm-d's utilization saturation detector** — that is
the whole defensibility argument ("our fullness means what the state-of-the-art
router's fullness means"). This skill keeps the claim true the same way the
`vllm`/`litellm` skills do: read the upstream source, freeze it into a reference
file, assert our code matches offline. Never guess an llm-d threshold or formula
from memory; read it from source via this skill.

## Authoritative sources

Repo: `llm-d/llm-d-inference-scheduler` (NOTE: the EPP framework MOVED here from
`kubernetes-sigs/gateway-api-inference-extension`; the last GIE release with the
full EPP is v1.5.0 — defaults were verified identical at both. The llm-d repo is
now authoritative). Read, at a pinned commit:

1. `pkg/epp/framework/plugins/flowcontrol/saturationdetector/utilization/detector.go`
   — the fullness math: `PodScore = max(WaitingQueue/QueueDepthThreshold,
   KVCacheUsage/KVCacheUtilThreshold)`; pool `Saturation` = mean over endpoints;
   stale metrics ⇒ score 1.0 (full).
2. `.../saturationdetector/utilization/config.go` — the DEFAULTS
   (queue_depth_threshold, kv_util_threshold, staleness) and the ">100% = 
   backpressure" doc semantics.
3. `pkg/epp/requestcontrol/admission.go` — the admission cut (sheddable requests
   rejected at Saturation >= 1.0 → HTTP 429).
4. Metric names the EPP scrapes: `pkg/epp/server/options.go` and
   `pkg/epp/framework/plugins/datalayer/extractor/metrics/factories.go`.

Fetch raw source with WebFetch, e.g.
`https://raw.githubusercontent.com/llm-d/llm-d-inference-scheduler/<ref>/<path>`.
Pin `<ref>` to a commit and record it in the reference header.

## The frozen reference

`tests/conformance/reference/llmd_scheduler.yaml` records the formula, the
defaults (queue=5, kv=0.80, cut=1.0), the stale-is-full principle, the five
metrics llm-d scrapes, and — just as important — `not_replicated`: the signals a
Prometheus-only observer CANNOT copy (prefix-cache matching needs the incoming
prompt + ZMQ KV events; active-request/token-load are router-internal; 50 ms
freshness). Do not try to fake those from aggregates.

## Workflow

### A. Verify (offline, no network) — first, and after any change
```bash
.venv/bin/python -m pytest tests/conformance/test_llmd_conformance.py -v
```
Proves capacity.yml's thresholds/cut/pool-mean/stale-fallback match the frozen
reference, and that the mock scenarios land on the right side of the admit cut.

### B. Refresh from upstream (online) — when checking for drift
1. WebFetch the four sources above at a pinned commit.
2. If a default or the formula changed: update the reference YAML **and**
   `prometheus/rules/capacity.yml` (header + expressions) **together**, then
   update the affected expectations in `tests/rules/capacity_test.yaml`.
3. Re-run step A plus `promtool test rules tests/rules/capacity_test.yaml`.

### C. Boundaries to respect
- The llm-d-pinned thresholds (5 / 0.80 / 1.0) are NOT operator tunables — do
  not move them to config/. Retuning them means diverging from llm-d; that is a
  deliberate decision that must update the reference (with a note) too.
- The fleetlm extensions (target_tokps, prefill_heavy, the learned ceiling) are
  OURS, not llm-d's — never present them as llm-d behavior. target_tokps is
  additionally chained to the TPOT SLO by tests/unit/test_capacity_consistency.py.

## Reporting

State the pinned commit you read, then each discrepancy as
`ours=<x> upstream=<y>` with the user-visible impact (which series/dashboards
change meaning). "Conformant at <commit>" is a real, useful result.
