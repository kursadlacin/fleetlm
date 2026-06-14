---
name: Bug report
about: Something is wrong in the metrics, rules, dashboards, exporter, or alerts
title: "[bug] "
labels: bug
---

## What happened

<!-- Describe the wrong behaviour. -->

## What you expected

## How to reproduce **offline**

The production system is unreachable for maintainers, so please reproduce with the
mocks if at all possible:

- Mock scenario used (`mocks/scenarios/*.yml`), or the exact `make` command:
- promtool test input / PromQL query / dashboard panel involved:

## Environment

- fleetlm commit / tag:
- Running via: `make up-dev` (mocks) / real targets / other
- Prometheus / Grafana / vLLM versions (if relevant):

## Logs / output

<!-- Paste relevant output. Never paste real API keys or PII. -->
