---
name: Feature request
about: Propose a new metric, rule, dashboard, alert, or capability
title: "[feat] "
labels: enhancement
---

## Problem / question to answer

<!-- What operational question can't be answered today? E.g. "is instance X
KV-bound or config-bound right now?" Keep it grounded in a real need. -->

## Proposed approach

<!-- Recording rule? Dashboard panel? Exporter metric? Alert? -->

## How it stays honest & verifiable

- Built only from **real** upstream counters (no fabricated numbers)?
- Can it be verified offline with a mock scenario / promtool test?
- Cardinality impact on live metrics (must stay low — no per-request labels)?

## Alternatives considered
