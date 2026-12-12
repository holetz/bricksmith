Template workflows: `genie-benchmarks.yml` and `routines.yml` select the CI environment with `BRICKSMITH_TEST_ENV` (the key
the resolver reads; `BRICKSMITH_ENVIRONMENT` is retired), so the Genie rehearsal no longer falls back to the `free`
context. The routines run step adds the `sdk` and `spark` extras the routines need, and `[hygiene] folders` declares
`platform` so a committed `platform/triage.jsonl` passes the hygiene check. See [Template](docs/how-to/template.md).
