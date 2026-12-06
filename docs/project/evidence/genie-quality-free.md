---
type: project
title: "Genie quality gate evidence: free environment"
description: "Remote test evidence for the Genie quality gate, bundle genie-test (spec 301, epic 281), on the free Databricks environment."
resource: "src/bricksmith/dab/genie_quality.py"
timestamp: "2026-12-06T11:30:00-03:00"
audience: both
authority: current
---

# Genie quality gate evidence: free environment

- Date: 2026-12-06
- Environment: `free` (explicit named profile from the main checkout's `.env`, serverless SQL warehouse); workspace
  host, profile and identity are intentionally not recorded (`<free-workspace-host>`)
- Versions: `databricks-sdk` 0.171.0, Databricks CLI 1.22.1
- Space: a throwaway space created through the SDK from a `GenieSpaceSpec` rendered by `render_space`, answering from
  the built-in sample table `samples.nyctaxi.trips`, with one sample question and one benchmark question (never the
  monitoring demo workspace, app or job)

## Scenario states

| Scenario | State | Note |
|---|---|---|
| `bundle genie-test --space probe --benchmark` resolves the deployed space by its declared title | passed | no `--space-id` given |
| The sample question reaches an executed SQL statement whose state is `SUCCEEDED` | passed | |
| Query history reports the statement as run by the asking identity (the profile's current user) | passed | identity compared, not recorded |
| A benchmark evaluation runs to `DONE`, its per-question assessment is stored as JSON and the command exits 0 | passed | the question was assessed `GOOD` (pass) |
| A second run compares question by question with the stored first run and finds no regression | passed | |
| Reading the verdict: an automatic `GOOD` result carries `manual_assessment=false` | observed | the flag marks a hand review, not a verdict; the adapter now reads `assessment` only (task 1.4) |
| A pass→fail regression, an identity mismatch, a failed message and a statement that did not succeed | not run live | needs a second identity or a deliberately broken space; proven offline with the fake Genie client in `tests/unit/dab/test_genie_quality.py` |
| An evaluation that times out or ends in a non-`DONE` status | not run live | proven offline with an injected clock |

## Cleanup

The space was trashed with `genie.trash_space` in a `finally` block; a listing afterwards held no space with the probe
title. The scratch project and its benchmark history files were deleted.
