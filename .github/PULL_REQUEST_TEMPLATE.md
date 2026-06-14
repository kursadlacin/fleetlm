<!-- Thanks for contributing to fleetlm! Keep this short and concrete. -->

## What & why

<!-- One or two sentences. Link the issue: Closes #123 -->

## How it was verified offline

<!-- The infra is unreachable, so verification must be deterministic & local. -->

- [ ] `make validate` is green
- [ ] Added/updated a test that **fails before and passes after** this change
- [ ] If a mock scenario reproduces it, named it here: `mocks/scenarios/…`

## Conventions checklist

- [ ] No hardcoded env-specific values (hosts/ports/UUIDs/paths/thresholds) — they live in `config/` + `.example`
- [ ] Rate math is counter-reset safe (`rate()` / `increase()`)
- [ ] Live metric cardinality stays low (no `end_user` / per-request labels)
- [ ] No real API keys / PII exposed (anonymised to `key_alias` or truncated hash)
- [ ] If vLLM metrics or the LiteLLM schema were touched: ran the matching skill and `tests/conformance/` is green

## Notes for reviewers

<!-- Anything non-obvious, trade-offs, follow-ups. -->
