---
type: project
title: "Bundle plan and apply evidence: free environment"
description: "Remote test evidence for reviewing a bundle deploy before applying it (spec 286, epic 281) on the free Databricks environment."
resource: "src/bricksmith/dab/**"
timestamp: "2026-12-05T23:59:00-03:00"
audience: both
authority: current
---

# Bundle plan and apply evidence: free environment

- Date: 2026-12-05
- Environment: `free` (explicit named profile, serverless); workspace host, profile and identity are intentionally
  not recorded (`<free-workspace-host>`)
- Versions: Databricks CLI 1.22.1 (`plan_version` 2)
- Bundle: a throwaway one-job bundle in a scratch directory (never the monitoring demo workspace, app or job)

## Scenario states

| Scenario | State | Note |
|---|---|---|
| `bundle plan --save` on a bundle with one new job: `+ resources.jobs.probe (create)`, `plan: 1 create`; saved file mode `0600` | passed | |
| `bundle apply` without `--apply`: re-plans, reports the remote state unchanged, deploys nothing | passed | |
| `bundle apply --apply`: deploys the saved plan through `databricks bundle deploy --plan`; the next plan is `1 skip` | passed | |
| Saved update plan, then the job is changed remotely by a separate deploy: `bundle apply --apply` exits 4 with `stale_plan` naming the job | passed | nothing was deployed by the refused apply |
| Destroy policy (`fail`, `warn`, `allow`) and `--allow-destroy` | not run | proven offline on synthetic plan JSON with an injected CLI runner; no resource was deleted or recreated live beyond the cleanup below |

## Cleanup

The job was removed with `databricks bundle destroy`; the following plan showed the job as a create again and the
job list held no probe job. The scratch bundle and saved plan files were deleted.
