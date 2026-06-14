---
name: add-alert
description: Add a new Prometheus alert rule to fleetlm with correct load-gating, configurable thresholds, email routing, and a promtool unit test. Use when adding or changing alerting behavior (model down, throughput, queue, latency, etc.).
---

# Add or change an alert

Every alert must be (a) **load-gated** where relevant to avoid idle-hour false
positives, (b) driven by a **configurable threshold**, and (c) covered by a
**promtool unit test** that checks both firing AND not-firing.

## Steps

1. **Threshold → config.** Add the tunable to `config/thresholds.yml` and to the
   `Thresholds` dataclass in `src/fleetlm/config/loader.py` (with a default).
   Never bake a magic number into the rule.

2. **Write the rule** in `prometheus/rules/alerts.yml`. Patterns:
   - *Down:* `up{job="vllm"} == 0` for `model_down_for` (+ consider `absent()`).
   - *Throughput collapse (LOAD-GATED):*
     ```
     rate(vllm:generation_tokens_total[5m]) < <thr>
       and (vllm:num_requests_running + vllm:num_requests_waiting) > <min_inflight>
     ```
     The `and (...) > min_inflight` is mandatory — without it the alert screams
     all night when traffic is zero.
   - *Queue pressure:* `vllm:num_requests_waiting > <thr>` for `queue_high_for`,
     or p99 of `vllm:request_queue_time_seconds` over threshold.
   - Always include helpful labels (`vllm_instance`, `model`) and an annotation
     that states the **evidence** (current value vs threshold).

3. **Route it.** Ensure `alertmanager/alertmanager.yml` routes the alert's
   severity to the email receiver; keep grouping by `alertname` + `vllm_instance`.

4. **Test it.** Add a case to `tests/rules/alerts_test.yaml` (promtool format)
   with at least:
   - an input series that SHOULD fire → assert the alert present, and
   - an **idle** input (zero traffic / low rate but no inflight) → assert the
     alert is ABSENT (false-positive guard).
   Run `make validate`.

## Reminder

Thresholds are environment-specific; ship sane defaults but document them. The
operator tunes `config/thresholds.yml`, never the PromQL.
