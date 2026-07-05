---
name: verify-stack
description: Verify fleetlm end-to-end with no real infrastructure — run the offline test gate and the mock-driven local stack, checking dashboards, the bottleneck verdict, and alert emails. Use before pushing changes or when confirming a feature works.
---

# Verify the stack offline (no GPU / no live infra)

Because the live air-gapped infra is unreachable from dev, correctness comes from
this offline verification. Run it before every push.

## 1. Fast gate

```bash
make validate
```
Runs: pytest (unit + dashboard catalog), promtool (rule lint + rule unit tests),
and `docker compose config`. Must be **green**. If promtool is skipped, ensure
Docker is running or `promtool` is on PATH (`PROM_IMAGE=...` to pin the image).

## 2. Full local stack with mocks

```bash
make up-dev
```
Brings up Prometheus + Grafana + Alertmanager + the **vLLM/DCGM mocks** + the
accounting exporter against a **seeded LiteLLM Postgres** + MailHog. No GPU
needed.

Check:
- **Prometheus `/targets`** — all mock targets UP.
- **Grafana :3000** (admin/admin) — Engineer + Manager dashboards populated.
- **Bottleneck verdict** — switch the mock scenario (see `mocks/scenarios/`:
  `healthy`, `hw_bound`, `kv_bound`, `config_bound`, `model_down`, `idle`) and
  confirm the verdict panel changes to the expected value.
- **Alerts/email** — trigger `model_down` / queue scenarios and confirm the
  alert fires in Alertmanager and the email lands in **MailHog** (:8025).
- **Capacity door (M9)** — the admission signal an external LB queries:
  ```bash
  curl -sG localhost:9090/api/v1/query --data-urlencode 'query=capacity:admit'
  ```
  healthy instance → `1`; queued scenarios (hw/config_bound) → `0` with
  `vllm_instance:fullness:ratio` > 1 (llm-d semantics: >100% = backpressure);
  `vllm_instance:saturated_tokps:est` (learned ceiling) appears ONLY for
  instances that have queued. Stop one vLLM mock container → its admit must flip
  to **0 within ~1 scrape (never go absent — stale-is-full)**, and return to 1
  after restart. Curly-brace PromQL via curl needs `--data-urlencode`.

```bash
make down
```

## 3. Scenario assertions (automated)

The promtool rule unit tests (`tests/rules/*_test.yaml`) encode each scenario's
expected recording-rule / alert outcome, including the **idle false-positive**
case (throughput alert must NOT fire with no traffic). Add a new scenario's
assertion here whenever you add a feature, so regressions are caught
automatically rather than by manual clicking.

## 4. Real-LiteLLM accounting check (optional, needs internet)

The seeded Postgres only *imitates* LiteLLM. To validate the exporter against a
genuine LiteLLM schema + real spend logging (no GPU/LLM):

```bash
make up-litellm        # real LiteLLM + Postgres + our OpenAI-compatible vLLM mock
make litellm-traffic   # teams/keys + requests -> real SpendLogs
curl -s 'localhost:9090/api/v1/query?query=litellm_requests_total'   # exporter reads the real DB
make down-litellm
```

Confirm: counts match the traffic, the no-alias key shows as a `key-…` truncated
hash, and no `end_user`/raw key appears. The offline conformance tests
(`tests/conformance/`) — maintained by the `litellm` skill — keep this honest
between runs without network. If LiteLLM renames a column, fix the single SQL in
`src/fleetlm/accounting/repository.py` and the frozen reference.
