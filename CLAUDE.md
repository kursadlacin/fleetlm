# CLAUDE.md — fleetlm

Operating manual for this repository. Read this before changing anything.

## What this is

An on-prem (air-gapped) observability layer for a GPU fleet running **multiple
vLLM instances** behind a **LiteLLM** gateway. It answers, at a glance and
defensibly:

1. **Engineers:** Where is the bottleneck *right now*, and is it **hardware-bound
   or config-bound**? (saturation, queueing, KV pressure, real GPU activity)
2. **Managers:** Jargon-free evidence for "why we need more / less hardware".
3. **Both:** Per-API-key / team / model **accounting** ("who uses how much").
4. **Ops:** Proactive **email alerts** when a model is down, throughput collapses,
   or the queue swells.

## The constraint that shapes every decision

**You (the developer) cannot reach the live infrastructure.** Code is written
outside, `git pull`ed inside the internal network, and run there by a human.
There is no live system to try things against. Therefore:

- **Test-first / verify offline.** Every feature ships with its own automatic,
  deterministic, isolated verification. `./scripts/validate.sh` must stay green.
  We never rely on "it works on the cluster" — we rely on tests + mocks + static
  reasoning. The mocks (`mocks/`, `src/fleetlm/mocks/`) let the *entire*
  stack run with no GPU.
- **Nothing environment-specific is hardcoded.** Hosts, ports, GPU counts/UUIDs,
  file paths, thresholds, metric names, SMTP — all live in `config/` + env. The
  operator adapts YAML, not Python. If you're tempted to hardcode a value, put it
  in `config/` with an `.example` and document it.
- **Write for the operator.** They can't ask the author and have no live system
  to probe. Error messages name the file and key; the README gives exact, ordered
  steps.

## Architecture

```
 config/  ──(make gen-targets)──►  prometheus/file_sd/*.json  ┐
                                                              │
 [vLLM #1..#N /metrics]  ─────────────────────────────────┐  │ scrape
 [DCGM exporter /metrics]  ───────────────────────────────┤  │
 [litellm-accounting-exporter /metrics] ◄─ro─ LiteLLM PG  ─┘  ▼
                                              Prometheus ─► recording rules ─► Grafana
                                                  │                            (engineer + manager)
                                                  └─► alert rules ─► Alertmanager ─► e-mail (SMTP)
```

- **vLLM** exposes `/metrics` (Prometheus) per instance — default ON. We add
  `model` + `vllm_instance` target labels so instances never blur.
- **DCGM exporter** (already installed) gives physical GPU metrics keyed by
  `(Hostname, gpu, UUID)`.
- **litellm-accounting-exporter** (this project, Python): reads LiteLLM's Postgres
  **read-only** (`LiteLLM_SpendLogs` + `LiteLLM_VerificationToken`) and exposes
  per `{key_alias, team, model}` request/token/spend metrics. The LiteLLM
  Prometheus callback is Enterprise — we do NOT use it.
- **Recording rules** compute saturation, restart-safe throughput, the GPU↔model
  bridge, and the bottleneck verdict. **Alert rules** are load-gated.

## Repo layout

```
config/        env-specific YAML (metrics_map, vllm_targets, gpu_pinning, thresholds) + .example
src/fleetlm/
  config/      typed YAML loaders + validation (the only config parser)
  mocks/       vllm + dcgm mock metric servers (scenario-driven; dev/test only)
  accounting/  LiteLLM accounting exporter (DB read, anonymise, collector)
  pinning/     gen_targets: config -> file_sd + model_gpu info-metric
prometheus/    prometheus.yml + rules/ (recording.yml, alerts.yml) + file_sd/ (generated)
grafana/       provisioning/ + dashboards/{engineer,manager}/*.json
alertmanager/  alertmanager.yml + templates/
mocks/         scenarios/*.yml (healthy, hw_bound, kv_bound, config_bound, model_down, idle), seed_litellm/
tests/         unit/ (python) · rules/ (promtool *_test.yaml) · dashboards/ (json catalog) · conformance/ (frozen upstream truth + checks) · integration/ (compose)
scripts/       validate.sh
docker/        Dockerfiles for the python services
```

## Commands

```bash
make venv         # .venv + install dev+exporter deps (one-time)
make test         # fast: pytest (unit + dashboard catalog)
make validate     # full offline gate: pytest + promtool + compose lint
make gen-targets  # render file_sd + model_gpu info-metric from config/
make up-dev       # full LOCAL stack with mocks (no real GPU); Grafana :3000
make up           # stack against REAL targets (production profile)
make up-litellm   # optional: REAL LiteLLM + mock inference to validate accounting (needs internet)
```

The vLLM mock also serves an OpenAI-compatible inference API
(`/v1/chat/completions`), so `make up-litellm` can route real LiteLLM traffic to
it and validate the accounting exporter against a genuine LiteLLM schema with no
GPU. See README "Higher-fidelity LiteLLM verification".

`validate.sh` runs promtool from the `prom/prometheus` image if the binary isn't
on PATH; override with `PROM_IMAGE=...` for a preloaded air-gapped image.

## Conventions

- **Canonical metric names.** Rules/dashboards reference the current-vLLM (v1)
  names in `config/metrics_map.yml`. Older clusters normalise old→canonical via
  `metric_relabel_configs` (commented example in `prometheus/prometheus.yml`) —
  do NOT fork the rules per version.
- **Counter-reset safe.** All throughput/rate math uses `rate()`/`increase()`.
  The accounting exporter re-reads cumulative totals from the DB each scrape, so
  its counters survive an exporter restart.
- **Low cardinality.** Live metric labels stay at `{key_alias, team, model,
  vllm_instance}`. NEVER add `end_user` (or other per-request high-cardinality
  fields) to live metrics — leave fine granularity to the DB.
- **Anonymise.** Real API keys never appear in metrics/panels; resolve to
  `key_alias`, else a truncated hash. DB user is read-only. KVKK/PII first.
- **Two analytics layers.** (1) Live low-cardinality Prometheus metrics (exporter)
  for now/SLOs/alerts. (2) **Deep selective OLAP** via a read-only Grafana Postgres
  datasource on `SpendLogs` (`grafana/dashboards/engineer/litellm-deep-analytics.json`)
  for per-key, per-hour-of-day, percentile, max/mean-concurrency questions Prometheus
  can't do. Never add per-key-by-hour-of-day to live metrics (cardinality). SQL
  dashboards must not SELECT PII columns (enforced by `test_sql_dashboard_pii.py`).
- **Storage is already durable; no extra DB needed.** Prometheus TSDB
  (`prometheus-data` volume) is the metrics DB — aggregates, so it does NOT grow
  with request count (a month is ~hundreds of MB at any traffic). Per-request data
  lives in LiteLLM `SpendLogs` (Postgres) and does scale with traffic. Docker logs
  are never read — safe to delete. `make down` keeps data; only `make down-clean`
  wipes it. Tune `PROM_RETENTION` (default 90d). See README "Storage, retention &
  growth" and `docs/spendlogs_scaling.md`.
- **Every feature ships its test.** No PR without a unit, rule, or catalog test
  that fails before and passes after.

## Bottleneck verdict (the core diagnostic)

Combine queue + KV cache + real tensor activity per instance:

| waiting (queue) | kv_cache_usage | tensor_active | Verdict |
| --- | --- | --- | --- |
| ~0 | – | – | **Healthy** — headroom |
| high | high | high | **HW-bound** — add GPUs |
| high | high | low | **KV/memory-bound** — KV space/quant/context |
| high | low | low | **Config-bound** — tune max_num_seqs / batched_tokens / concurrency |

Encoded in `prometheus/rules/bottleneck.yml` as `bottleneck:state` (0 Healthy ·
1 HW-bound · 2 KV-bound · 3 Config-bound); surfaced to managers as a "capacity
verdict" panel with supporting evidence. Its three thresholds (queue_warn,
kv_high, tensor_high) live in that rule file's header — the alert thresholds
(`config/thresholds.yml`) are separate.

## Pitfalls (do not relearn these the hard way)

- **Don't disable the vLLM metrics endpoint.** It's on by default; never add a
  flag that turns it off.
- **One API server per vLLM instance** is assumed. Multiple API servers/workers
  need Prometheus multiprocess mode (shared dir) and lose some process metrics.
- **Counters reset on restart** — always `rate()`/`increase()`.
- **GPU↔model has no shared label.** The bridge is the `gpu_pinning.yml` →
  `model_gpu{model,Hostname,gpu}` info-metric joined in recording rules. It works
  while empty (panels show "pinning not defined").
- **Cardinality explosions** come from per-user labels — keep them out of live.
- **Idle false alarms.** Low throughput is normal with no traffic. Throughput
  alerts are load-gated (`... and (running+waiting) > min_inflight`).
- **Histogram `le` formatting.** When a rule filters a *specific* bucket (e.g. SLO
  goodput in `prometheus/rules/slo.yml`), a whole-number bound is `le="1.0"` (not
  `le="1"`) in real Prometheus — match it with a regex `le=~"1(\\.0)?"` (PromQL
  needs the `\\.` escape). Fractional bounds (`0.5`, `0.05`) are unambiguous.
  Getting this wrong = a silently empty series, not an error.
- **Adding an exporter SQL column touches four places.** When `AcctRow` / the
  accounting SQL gains a column (e.g. `errors` from `status`), update: (1) the
  `_BASE_SQL` projection + the `AcctRow(...)` row mapping (`r[N]`), (2) the frozen
  reference `tests/conformance/reference/litellm_schema.yaml` (`columns` +
  `exporter_requires`), (3) the dev seed `mocks/seed_litellm/init.sql`, and
  (4) `tests/unit/test_repository.py` — its fake DB rows are fixed-width tuples,
  so a new column = an `IndexError` until you widen them. Conformance + that unit
  test catch (2)–(4) offline.
- **DCGM `clock_throttle_reasons` is a BITMASK, not a count.** Bits 1 (GPU_IDLE)
  and 2 (APP_CLOCKS) are BENIGN; only `> 2` is a real thermal/power throttle. The
  idle bit on a quiet GPU would otherwise read as "throttled". `gpu:throttled` and
  the `GpuThrottled` alert both use `> 2`.
- **Compute vs memory-bandwidth.** `model:gpu_dram_active:max` (HBM activity, from
  the optional DCGM DCP field `DCGM_FI_PROF_DRAM_ACTIVE`) vs `model:gpu_tensor_active:max`
  is the discriminator: high HBM + low tensor = memory-bandwidth-bound (decode-heavy)
  — more tensor FLOPs won't help. Both optional; rules/panels empty where DCGM
  doesn't export the profiling fields.
- **Unauthenticated endpoints.** Even on the internal network, restrict access
  and show no real keys/PII.

## Status & where to look next

All milestones M0–M6 are implemented and verified offline (mocks + promtool +
unit/catalog tests) AND end-to-end on the local mock stack:

- **Serving** (M1): per-instance scrape, restart-safe throughput, latency p99,
  saturation — `prometheus/rules/recording.yml`, `grafana/dashboards/engineer/vllm-serving.json`.
- **GPU bridge** (M2): DCGM ↔ model via `gpu_pinning.yml` → `model_gpu` →
  `model:gpu_*` rules — verified `model:gpu_tensor_active:max` per model.
- **Bottleneck verdict** (M3): `prometheus/rules/bottleneck.yml` →
  `bottleneck:state` (0/1/2/3). Verified hw/healthy/config separation live.
- **Accounting** (M4): `src/fleetlm/accounting/` reads LiteLLM Postgres
  read-only; anonymised `{key_alias, team, model}`; verified incl. no-alias →
  truncated hash, no `end_user`.
- **Alerting + email** (M5): `prometheus/rules/alerts.yml` (load-gated),
  `alertmanager/`; verified ModelDown → email in MailHog.
- **Manager & time views** (M6): `grafana/dashboards/manager/*`,
  `engineer/time-analysis.json`.
- **Efficiency retrospective** (M7): "looking back, what would have been better?"
  Built ONLY from real vLLM v1 counters (prefix/mm cache, preemptions, prefill/
  decode phase split) so it is defensible, not hypothetical. Recording rules in the
  `vllm_efficiency` group of `recording.yml` (`vllm_instance:prefix_cache_hit_ratio`,
  `:mm_cache_hit_ratio`, `:preemptions:rate5m`, `:prefill_time_fraction`), dashboard
  `engineer/efficiency-retrospective.json`, tests `tests/rules/efficiency_vllm_test.yaml`.
  The honest framing matters: **MEASURED** = realized cache savings / preemption
  waste; **ESTIMATED** = % of the window config- vs KV- vs HW-bound (from
  `bottleneck:*`, via `avg_over_time`), i.e. "a tuning change vs more hardware would
  have helped"; **NOT built** = exact-optimal batch size / precise gain from a given
  VRAM allocation (needs a simulator — we don't fabricate a number). Preemptions are
  the tell that splits KV-bound (evicts & recomputes) from config-bound (~0). The
  `vision` mock scenario exercises the multimodal/encoder cache. (Cluster cost/idle/
  queue-prediction rules live separately in `prometheus/rules/efficiency.yml`.)
- **Engine fit advisor** (M8): cross-engine guidance done HONESTLY. You cannot
  predict "TensorRT/SGLang would be N% better" from vLLM data — only a real A/B
  (canary via LiteLLM routing) yields that. So this ships: (a)
  `model:compute_idle_fraction:ratio` — a load-gated CEILING on what any more
  compute-efficient engine/config could reclaim (1 − tensor_active, gated; near 0 =
  at the silicon limit); (b) `config/engine_features.yml` — a CITED matrix mapping
  each engine's strength (vllm/trtllm/sglang) to the bottleneck it targets, rendered
  by `gen_targets` into the `engine_feature` info-metric; (c) dashboard
  `engineer/engine-advisor.json`. Never emits a fabricated "% better". Tests:
  `tests/unit/test_engine_features.py`, the headroom cases in
  `tests/rules/efficiency_vllm_test.yaml`. Rivals are scrapeable for a real A/B
  (SGLang `sglang_*`; TensorRT-LLM via Triton/Dynamo — native `trtllm-serve`
  `/metrics` is still upstream-pending), and would map to canonical roles via a
  per-engine profile + a future `sglang` conformance skill (use a `framework`
  label, NOT `engine` — vLLM already uses `engine` for the DP index).

- **Capacity / admission signal** (M9): "does this instance have room?" as
  Prometheus series an OPERATOR-OWNED load balancer queries pre-route (fleetlm
  stays observer; signal is advisory). Core is a CITED copy of llm-d's
  utilization detector — `vllm_instance:fullness:ratio` = max(waiting/5,
  kv/0.80), >1.0 = backpressure; `model:fullness:avg` (pool mean, the fallback
  trigger); `capacity:admit` (cut at 1.0, down/stale instance answers 0, never
  absent). Frozen upstream truth + what is deliberately NOT replicable
  (prefix-affinity, in-flight counters, 50ms freshness):
  `tests/conformance/reference/llmd_scheduler.yaml` +
  `test_llmd_conformance.py`. fleetlm extensions in `capacity:admit_strict`:
  speed promise (learned ceiling `vllm_instance:saturated_tokps:est` — 0.95
  quantile of tok/s while queued, 7d, measured never configured — ÷ target 20
  tok/s = 1/TPOT SLO, sync enforced by `test_capacity_consistency.py`) +
  prefill-storm gate (fraction ≥ 0.5); both gates default OPEN when their
  signal is absent. Rules `prometheus/rules/capacity.yml`, dashboard
  `engineer/capacity-admission.json`, promtool `tests/rules/capacity_test.yaml`.
  Added `cache_config_info` role (llm-d parity; upstream quirk: NO model_name
  label — flagged `labels_from_config` in the vllm reference). LoRA info metric
  deliberately deferred (no LoRA in fleet).

`make validate` is the gate; `make up-dev` runs the whole thing with mocks.
Plan: `~/.claude/plans/1-ba-lam-ve-al-ma-prancy-meteor.md`. Skills for common
tasks under `.claude/skills/` (add-model, verify-stack, add-alert, llmd).

## Upstream conformance (because the infra is unreachable)

The two hardest-to-verify surfaces are the **vLLM metric names/labels** and the
**LiteLLM Postgres schema** — we can't probe either live. They are pinned to the
real upstream source and checked offline:

- **`vllm` skill** (`.claude/skills/vllm/`) reads vLLM's Prometheus definitions
  from `vllm-project/vllm` and freezes them in
  `tests/conformance/reference/vllm_v1_metrics.yaml`.
- **`litellm` skill** (`.claude/skills/litellm/`) reads `BerriAI/litellm`'s
  `schema.prisma` and freezes it in
  `tests/conformance/reference/litellm_schema.yaml`.
- DCGM field names + units are frozen from `NVIDIA/dcgm-exporter` in
  `tests/conformance/reference/dcgm_metrics.yaml`.
- **`llmd` skill** (`.claude/skills/llmd/`) reads llm-d's utilization
  saturation-detector source (`llm-d/llm-d-inference-scheduler`; the EPP moved
  there from `kubernetes-sigs/gateway-api-inference-extension`) and freezes the
  fullness math + defaults (queue=5, kv=0.80, cut=1.0, stale=full) in
  `tests/conformance/reference/llmd_scheduler.yaml` — the proof that
  `capacity.yml` copies llm-d rather than inventing a formula. Its llm-d-pinned
  thresholds are NOT operator tunables; retuning = deliberate divergence,
  update reference + rules + promtool tests together.
- `tests/conformance/test_*_conformance.py` assert `metrics_map.yml`, the rules,
  the mock, the exporter SQL, the seed, and the label set all match the frozen
  truth — deterministically, with no network (part of `make validate`). They also
  check PromQL **type** use (rate() only on counters, histogram_quantile only on
  histograms), that mock **scenarios** land in the bottleneck truth-table regions
  (thresholds parsed from `bottleneck.yml`), and that DCGM MiB→bytes conversions
  exist.

Key facts these encode: vLLM counters are scraped with a `_total` suffix
(`vllm:prompt_tokens` → `vllm:prompt_tokens_total`); v1 adds an `engine` label to
every metric; LiteLLM identifiers are quoted/case-preserving (`"startTime"`); the
SpendLogs↔VerificationToken join is on the **hashed** key (`api_key`==`token`);
DCGM `DCGM_FI_DEV_FB_USED/FREE` are in **MiB**, not bytes (the `model:vram_*_bytes`
rule multiplies by 1024²). Before changing either surface, invoke the matching
skill and keep its conformance test green.

Beyond the offline gate, two heavier checks exist for real-DB fidelity:
`make test-integration` (or `scripts/test_integration.sh`) runs the exporter SQL
against a throwaway seeded Postgres, and `make up-litellm` validates it against a
genuine LiteLLM proxy. `tests/unit/test_mock_http_servers.py` exercises the mock
HTTP servers (real sockets: `/metrics`, `/healthz`, OpenAI inference).
