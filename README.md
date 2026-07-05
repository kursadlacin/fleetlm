<p align="center">
  <img src="docs/assets/logo.png" alt="fleetlm" width="440">
</p>

**fleetlm** is on-prem (air-gapped) observability for a GPU **fleet** running
multiple **vLLM** instances behind a **LiteLLM** gateway: per-model health &
saturation, a hardware-bound-vs-config-bound **bottleneck verdict**,
**SLO/goodput** attainment (share of requests meeting TTFT / queue-wait / TPOT
targets), **error rate & availability** (authoritative, from LiteLLM's `status`),
**GPU health** (throttling / ECC / XID) and a **compute-vs-memory-bandwidth**
split (tensor vs HBM activity), per-key/team/model **accounting**, and proactive
**email alerts** — built on open-source Prometheus + Grafana + Alertmanager only
(no enterprise features).

> Designed to be verified with **no live infrastructure**: mock vLLM/DCGM
> services and a seeded LiteLLM Postgres let the whole stack run on a laptop.
> See `CLAUDE.md` for the architecture and conventions.

## Developer quickstart (outside the internal network)

```bash
make venv         # create .venv, install deps
make validate     # offline gate: pytest + promtool + compose lint  ← must be green
make up-dev       # full local stack with mocks (no GPU needed)
# Grafana:      http://localhost:3000  (admin / admin)
# Prometheus:   http://localhost:9090
# Alertmanager: http://localhost:9093
make down
```

## Higher-fidelity LiteLLM verification (optional, needs internet)

The fast path above seeds a Postgres that *imitates* LiteLLM's schema. To validate
the accounting exporter against the **real** LiteLLM schema and real spend logging
— still with no GPU/LLM — run a real LiteLLM OSS proxy and drive traffic through
our OpenAI-compatible vLLM mock:

```bash
make up-litellm        # real LiteLLM + its Postgres + mock inference (pulls the litellm image)
make litellm-traffic   # creates teams/keys and sends requests -> real SpendLogs
# exporter (read-only) reads the real DB; check Grafana "Usage & Accounting" or:
#   curl -s localhost:9090/api/v1/query?query=litellm_requests_total
make down-litellm
```

LiteLLM owns its DB schema (Prisma migrations on first boot). One key is created
without an alias to exercise the truncated-hash anonymisation. This is a dev
verification harness — the air-gapped operator would pre-load the `litellm` image
if they want to run it. (Validated 2026-06-13: the exporter SQL matches the live
schema; see `tests/conformance/reference/litellm_schema.yaml`.)

`make litellm-traffic` drives **phased concurrent** load (warmup → steady → burst),
so the **"LiteLLM Gateway — Full Metrics"** dashboard shows every `litellm_*` metric
plus the **MAX / MIN parallel requests** on the machine. Concurrency is derived from
the real `SpendLogs` start/end intervals (`litellm_concurrent_requests_peak`), so it
is correct regardless of scrape timing.

## Deep, selective analytics (SpendLogs SQL)

Two complementary layers:

- **Live metrics (Prometheus exporter):** low-cardinality `{key_alias, team, model}`
  request/token/spend/latency + alerting. Best for "what's happening now" and SLOs.
- **Deep analytics (SQL):** for **selective, historical, per-key** questions Prometheus
  can't answer — "for *this* API key, over the last month, between 11:00–11:30 local
  time: how many requests, which models, p95 latency, TTFT, context tokens, and the
  **max & mean parallel** requests". This is an OLAP query over LiteLLM's per-request
  `SpendLogs`, surfaced via a **read-only Grafana Postgres datasource** and the
  **"LiteLLM — Deep Analytics (SpendLogs SQL)"** dashboard. Pick `key_alias`, `tz`,
  and an hour window (`from_hour`/`to_hour`, decimals — `11`–`11.5` = 11:00–11:30),
  set the date range, and read the numbers. PII columns (`end_user`,
  `requester_ip_address`, raw key) are never selected (enforced by
  `tests/conformance/test_sql_dashboard_pii.py`).

  Production: point the datasource at the real LiteLLM DB with a **read-only** user via
  `LITELLM_PG_*` env (see `docker-compose.yml`). For system-level vLLM queue by
  time-of-day, the Prometheus **"Time-based Load Analysis"** dashboard's heatmap +
  window-summary stats (avg queue, processed, p95, max/mean concurrent over the
  selected range) — needs `PROM_RETENTION` long enough (default 90d).

## Capacity / fullness signal (the load-balancer door)

"Does this instance have room for one more request?" — answered as Prometheus
series your **own application-level load balancer** can query before routing
(fleetlm stays an observer; vLLM itself never rejects — the signal is advisory):

| Series | Meaning |
| --- | --- |
| `vllm_instance:fullness:ratio` | llm-d's PodScore, verbatim: `max(waiting/5, kv_usage/0.80)`. **Exceeds 1.0 by design** — 10 waiting requests read as 2.0 (200%); the overshoot is the backpressure signal. |
| `model:fullness:avg` | llm-d's pool saturation: mean over a model's replicas. The **fallback trigger** — "is the big model full, send traffic to the fallback model?" reads from this. |
| `capacity:admit` | 0/1 at llm-d's cut (`fullness < 1.0`), and 0 for a down/stale instance (an unobservable endpoint counts as full — llm-d's rule, so a consumer never misreads "no data" as "room"). |
| `capacity:admit_strict` | `admit` AND everyone keeps **≥ 20 tok/s** (learned throughput ceiling ÷ the TPOT SLO target — the two files are kept in sync by a unit test) AND no prefill storm (≥ 50% of engine time reading prompts). Both extension gates default open while their signal is absent. |
| `vllm_instance:admit_headroom:requests` | how many MORE concurrent requests fit before someone drops below the promised speed. |

The fullness math is a cited copy of **llm-d's utilization saturation detector**
(defaults queue=5, kv=0.80, cut at 1.0), frozen with source pointers in
`tests/conformance/reference/llmd_scheduler.yaml` and enforced by conformance
tests. The throughput ceiling is **measured, never configured**: the 0.95-quantile
of generation tok/s observed while a queue existed (a queue proves the engine was
flat out), over 7 days — blank until the instance first saturates.

Consume it with one HTTP call from your LB:

```bash
curl -s 'http://<prometheus>:9090/api/v1/query?query=capacity:admit'
# -> per (vllm_instance, model): value "1" (room) or "0" (full / down)
curl -s 'http://<prometheus>:9090/api/v1/query?query=model:fullness:avg'
# -> per model: 0.4 = plenty of room · 1.0+ = saturated, use the fallback model
```

Honest limits: the data is **~30–45 s old** (scrape + rule eval). That is fine
while the average request lifetime is much longer than the data age (long decodes
— the usual case here); it is NOT a 50 ms-fresh router like llm-d. Per-request
prefix-cache affinity, in-flight token accounting and session stickiness are
deliberately **not** replicated — they need the incoming prompt and router-internal
state (see `not_replicated` in the llm-d reference). Tips for the LB side: prefer
weighting by `admit_headroom` over argmax (avoids thundering-herd onto one
instance), or borrow llm-d's probabilistic admission — reject with probability
`min(fullness⁵ × 300, 1)`.

## Storage, retention & growth

You do **not** need to wire vLLM to a database — and you do **not** need a separate
long-term DB for a month of data. Two things already store your data durably:

| Question | Stored where | Grows with request count? | Notes |
| --- | --- | --- | --- |
| Serving metrics (queue, throughput, GPU, latency p95) | **Prometheus TSDB** (`prometheus-data` volume) | **No** — they're *aggregates* (fixed cardinality) | ~hundreds of MB for a month whether you serve 1K or 1.5M req/mo |
| Per-request records (who/what/when/tokens/latency) | **LiteLLM `SpendLogs`** (Postgres) | **Yes** — 1 row per request | 1.5M rows/mo is small for Postgres; the deep-analytics SQL reads it |

Key points:

- **Prometheus *is* the database.** It writes a time-series DB to the persistent
  `prometheus-data` volume — not docker logs. **Deleting docker logs is safe**; this
  system never reads them. A month (or several) of vLLM serving metrics is already
  queryable as long as the volume persists.
- **Metrics don't grow with traffic.** `vllm:generation_tokens_total` is a counter
  that just increments; `num_requests_waiting` is a gauge. Request *count* adds no
  series. So 1.5M req/mo does not bloat the metrics DB — only the per-request
  `SpendLogs` rows scale with traffic.
- **Don't wipe the volume.** `make down` / `make up` keep your data; only
  `make down-clean` (`docker compose down -v`) deletes it. Set
  `PROM_RETENTION` (default `90d`) to whatever your disk allows (e.g. `180d`, `365d`).
- **Per-request at scale (1.5M/mo+):** index and (for multi-year) partition
  `SpendLogs` — see `docs/spendlogs_scaling.md`. (The schema is LiteLLM's; we read it
  read-only, so this is a DBA-side suggestion.)

## Bring-up on the internal network (air-gapped)

1. **Move images in.** On a connected machine, pull + save the images this stack
   uses (pin tags in a `.env`), e.g.:
   ```bash
   docker save prom/prometheus:v3.1.0 grafana/grafana:11.4.0 \
               prom/alertmanager:v0.27.0 -o images.tar
   # ...plus the locally-built fleetlm images (exporter, mocks)
   ```
   Copy `images.tar` inside and `docker load -i images.tar`.

2. **`git pull`** this repo inside the network.

3. **Fill in config** (copy the `.example` files and edit):
   ```bash
   cp config/vllm_targets.yml.example config/vllm_targets.yml   # one entry per vLLM instance
   cp config/gpu_pinning.yml.example  config/gpu_pinning.yml    # model -> GPUs (may stay empty)
   cp config/exporter.env.example     config/exporter.env       # read-only LiteLLM DB DSN
   # config/metrics_map.yml and config/thresholds.yml ship with sane defaults
   ```
   Set the DCGM and accounting-exporter targets in `prometheus/prometheus.yml`.

4. **Create a read-only DB user** for the accounting exporter (psql):
   ```sql
   CREATE USER fleetlm_ro WITH PASSWORD 'CHANGE_ME';
   GRANT CONNECT ON DATABASE litellm TO fleetlm_ro;
   GRANT USAGE ON SCHEMA public TO fleetlm_ro;
   GRANT SELECT ON "LiteLLM_SpendLogs", "LiteLLM_VerificationToken" TO fleetlm_ro;
   ```

5. **Render targets and start:**
   ```bash
   make gen-targets    # config/ -> prometheus/file_sd/*.json
   make up             # production profile (real targets)
   ```

6. Open Grafana, find the **fleetlm** folders (Engineer / Manager).

### If the LiteLLM/accounting side shows no data

Work through the signals in order — each one isolates a different failure class:

1. **`docker logs <litellm-accounting-exporter container>`.** The exporter names
   its problem:
   - `ValueError: LITELLM_DB_DSN is required` + crash-loop → the env var never
     reached the container (root `.env` not created/filled — see step 3).
   - `startup DB check FAILED (OperationalError): password authentication failed`
     → wrong user/password in the DSN (a `CHANGE_ME` placeholder still in `.env`?).
   - `... could not translate host name` / `connection timed out` → wrong
     host/port, a firewall, or Postgres not accepting the exporter's IP
     (`listen_addresses`, `pg_hba.conf`).
   - `... permission denied for table` → the step-4 `GRANT SELECT` is missing.
   - `... relation "LiteLLM_SpendLogs" does not exist` → DSN points at the wrong
     database, or LiteLLM was deployed with a non-default Postgres schema — then
     `ALTER ROLE fleetlm_ro SET search_path = <that_schema>;`
2. **`curl -s http://<exporter>:9105/metrics | grep litellm_accounting_up`** —
   `0` means every DB read fails (the log line above says why); `1` means the
   exporter side is healthy.
3. **`up == 1` but panels empty** → LiteLLM is not writing spend logs. Check
   `SELECT count(*) FROM "LiteLLM_SpendLogs";` grows with traffic, and that the
   LiteLLM config does **not** set `general_settings.disable_spend_logs: true`.
4. **Prometheus target DOWN** (`up{job="litellm_accounting"} == 0` in
   Prometheus → Targets) while the container runs → name/network mismatch: the
   scrape target `litellm-accounting-exporter:9105` in `prometheus/prometheus.yml`
   must resolve from the Prometheus container.

## Adding a model later

Add one entry to `config/vllm_targets.yml` (and optionally `config/gpu_pinning.yml`),
run `make gen-targets`, reload Prometheus. See `.claude/skills/add-model`.

## Security / KVKK

- The accounting exporter uses a **read-only** DB user and never exposes real API
  keys (only `key_alias` or a truncated hash). No per-end-user labels on live
  metrics.
- Metric endpoints can be unauthenticated by default — bind them to the internal
  interface and restrict access; don't expose real keys/PII on panels.

## Contributing

Contributions are welcome. The architecture and the (strict) conventions live in
[`CLAUDE.md`](CLAUDE.md); the build/test/PR workflow is in
[`CONTRIBUTING.md`](CONTRIBUTING.md). Golden rule: **every change ships with a
test, and `make validate` stays green** — there is no live system to fall back
on. CI runs the same offline gate on every pull request.

## License

Licensed under the **Apache License 2.0** — see [`LICENSE`](LICENSE). You (and
your company) may use, modify, and self-host it freely, including in commercial
settings; the license includes an explicit patent grant. By contributing, you
agree your contribution is licensed under the same terms.
