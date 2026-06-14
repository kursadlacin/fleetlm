# Contributing to fleetlm

Thanks for your interest in improving **fleetlm** — on-prem, air-gapped
observability for vLLM/LiteLLM GPU fleets. This guide is short on purpose; the
deep conventions live in [`CLAUDE.md`](CLAUDE.md), which is the operating manual
for the repo. Please read it before a non-trivial change.

## The one rule that shapes everything

**The production system is unreachable.** Code is written outside, `git pull`ed
into an air-gapped network, and run there by an operator who cannot ask the
author. So we never rely on "it works on the cluster" — we rely on tests, mocks,
and static reasoning. Concretely:

- **Every change ships with its own test** — a unit test, a promtool rule test,
  or a dashboard catalog entry that *fails before and passes after*. No
  exceptions, including for "obvious" one-liners.
- **`make validate` must stay green.** It is the gate (`pytest` + `promtool` rule
  tests + Prometheus config check + `docker compose config` lint).
- **Nothing environment-specific is hardcoded.** Hosts, ports, GPU UUIDs, paths,
  thresholds, metric names, SMTP — all live in `config/` + env with an
  `.example`. If you're tempted to hardcode a value, put it in `config/` instead.
- **Write for the operator.** Error messages name the file and the key; docs give
  exact, ordered steps.

## Quick start

```bash
make venv         # one-time: .venv + dev/exporter deps
make validate     # the full offline gate — must pass
make up-dev       # full local stack with mocks (no GPU); Grafana at :3000
make down         # stop (keeps data)
```

You need **Python 3.9+** and **Docker** (for `make validate`'s promtool/compose
checks and for `make up-dev`). No GPU and no live infrastructure are required —
the mocks (`mocks/`, `src/fleetlm/mocks/`) drive the entire stack.

## Workflow

1. **Branch** off `main` (`feat/…`, `fix/…`, `docs/…`).
2. **Make the change + its test.** Run `make validate` locally until green.
3. **Conventions** (full list in `CLAUDE.md`): canonical metric names live in
   `config/metrics_map.yml`; all rate math is counter-reset safe (`rate()` /
   `increase()`); keep live metric cardinality low (never add `end_user` or other
   per-request labels); never expose real API keys/PII (anonymise to `key_alias`
   or a truncated hash).
4. **Upstream-facing surfaces are pinned.** If you touch vLLM metric
   names/labels or the LiteLLM Postgres schema, run the matching skill
   (`.claude/skills/vllm`, `.claude/skills/litellm`) and keep the conformance
   tests in `tests/conformance/` green — we cannot probe those systems live.
5. **Open a PR** against `main` and fill in the template. CI runs `make validate`.

## Handy skills (optional, for Claude Code users)

This repo ships task skills under `.claude/skills/` that encode the safe way to
do common changes:

- `add-model` — onboard a new vLLM instance/model (targets, pinning, dashboards).
- `add-alert` — add a load-gated Prometheus alert with a promtool test.
- `verify-stack` — run the offline gate + mock stack and check the verdict/emails.
- `vllm` / `litellm` — re-ground metric names / DB schema against upstream.

They are plain Markdown — readable and useful even without Claude Code.

## Reporting bugs & proposing features

Use the GitHub issue templates. Because reviewers usually can't reproduce against
real hardware, include the **mock scenario** (`mocks/scenarios/*.yml`) or a
promtool test input that reproduces the behaviour whenever you can.

## Licensing of contributions

By submitting a contribution you agree it is licensed under the same terms as the
project (see [`LICENSE`](LICENSE)).
