---
name: add-model
description: Onboard a new vLLM instance/model into fleetlm — update scrape targets, GPU pinning, and dashboards with minimal manual steps. Use when a new model or vLLM instance is deployed on the fleet and must appear in monitoring.
---

# Add a model / vLLM instance to observability

Goal: a newly deployed vLLM instance shows up in Prometheus, the dashboards, and
alerting with **one config edit + a render step** — no rule or dashboard surgery.

## Steps

1. **Add the scrape target.** Append one entry to `config/vllm_targets.yml`:
   ```yaml
   - instance: <unique-stable-id>     # becomes the vllm_instance label
     model: <human-friendly-name>     # becomes the model label
     host: <ip-or-host>
     port: <metrics-port>             # vLLM /metrics port (default 8000)
   ```
   `instance` must be unique and stable; it's how this instance is distinguished
   from every other (even if two serve the same underlying model_name).

2. **(Optional) Pin GPUs.** If you want GPU temperature/activity correlated with
   this model, add it to `config/gpu_pinning.yml` under `pinning:` with the
   `{hostname, gpu, uuid}` entries. The `hostname`/`gpu` MUST match the labels
   your DCGM exporter emits. Skipping this is fine — GPU↔model panels just show
   "pinning not defined" for it.

3. **Render + reload.**
   ```bash
   make gen-targets        # rewrites prometheus/file_sd/vllm.json (+ model_gpu.json)
   ```
   Prometheus picks up file_sd changes automatically; no restart needed. If
   running the prod profile, confirm the new target is UP in Prometheus
   (`/targets`).

4. **Verify offline first (recommended before touching prod).** Add the instance
   to a mock scenario and run `make validate`, or point a `vllm-mock` at the new
   instance name to confirm labels flow through to the dashboards.

## Notes / pitfalls

- Dashboards use a `vllm_instance` / `model` template variable, so new instances
  appear in the dropdowns automatically — no dashboard JSON edits.
- **Capacity signal is automatic too** (M9): `capacity:admit` /
  `vllm_instance:fullness:ratio` cover the new instance with zero config. Its
  learned throughput ceiling (`vllm_instance:saturated_tokps:est`) is honestly
  ABSENT until the instance first builds a queue — until then admission falls
  back to the queue+KV gates alone; this is expected, not a bug.
- Do NOT disable the vLLM metrics endpoint on the new instance.
- Prefer one API server per instance (multi-API-server needs Prometheus
  multiprocess mode and loses some process metrics).
- Re-running `gen-targets` is idempotent and safe.
