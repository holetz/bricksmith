---
type: project
title: "Cost usage table evidence: free environment"
description: "Remote test evidence for the project cost table statements (spec 538, epic 527) on the free Databricks environment: unsupported there, residual for the corporate profile."
resource: "tests/remote/test_cost_usage.py"
timestamp: "2026-12-12T03:20:00-03:00"
audience: both
authority: current
---

# Cost usage table evidence: free environment

- Date: 2026-12-12
- Environment: `free` (explicit named profile, serverless SQL warehouse). The workspace host, profile, identity and ids
  are intentionally not recorded (`<free-workspace-host>`).
- Command: `BRICKSMITH_RUN_REMOTE_TESTS=true uv run --group remote pytest tests/remote/test_cost_usage.py -q -rs`
- Result: 3 skipped, 0 passed, 0 failed.

## Scenario states

| Scenario | State | Note |
|---|---|---|
| The usage statement runs and every row is attributed | unsupported | the probe of `system.billing.usage` answered `unknown` (a `BadRequest` from the warehouse) |
| A declared job attributes its rows | unsupported | same probe result |
| The wasted-runs statement prices failed runs | unsupported | same probe result |

## Residual

The statements are not proven live. The proof stays open for the corporate profile, selected explicitly; the profile
was not switched after the failure. What is proven instead:

- The statements, the attribution rule and the row shaping, offline over synthetic rows (`tests/unit/costs`).
- The `CostUsageTable` task, its options and schemas, offline over a fake SQL source (`tests/unit/tasks`).
- The remote test skips with a message naming why, so a workspace that can read `system.billing` runs it unchanged.

`effective_cost` is left null: the `system.billing` cost columns are not confirmed on any profile yet.
