---
type: project
title: "Genie usage tables evidence: free environment"
description: "Remote test evidence for the Genie usage collectors and tracking dashboard (spec 312, epic 281) on the free Databricks environment."
resource: "src/bricksmith/dab/genie_usage.py"
timestamp: "2026-12-06T11:15:00-03:00"
audience: both
authority: current
---

# Genie usage tables evidence: free environment

- Date: 2026-12-06
- Environment: `free` (explicit named profile from the main checkout's `.env`, serverless SQL warehouse). The
  workspace host, profile, identity and resource ids are intentionally not recorded (`<free-workspace-host>`).
- Versions: `databricks-sdk` 0.171.0, Databricks CLI 1.22.1
- Space: a throwaway space created through the SDK on the built-in sample table `samples.nyctaxi.trips`, asked one
  question. The monitoring demo workspace, app and job were never touched.

## Scenario states

| Scenario | State | Note |
|---|---|---|
| The `messages` collector reads the space's conversation through the real SDK (`SdkGenie`) | passed | one row; `status=COMPLETED`, `failed=False`, `has_sql=True`, created time parsed from epoch milliseconds |
| Message text is left out by default | passed | `question`, `answer` and `sql` were null; the target was not a declared text scope |
| A negative rating sent through `send_message_feedback` reaches the `messages` row and a `feedback` row | passed | `rating=negative`, `source=rating` |
| The cost statement (`system.billing.usage` joined with `system.billing.list_prices`) runs on the Free warehouse | passed | `SUCCEEDED`, 4 day/SKU rows for the warehouse over 7 days |
| The tracking dashboard renders and is accepted by the Lakeview API | passed | created and trashed; its datasets pointed at placeholder names, so the queries were not run |
| `GenieUsageTable` writing the four tables through a deployed job (Spark merge) | not run live | the frame build and declaration are proven offline with a fake Spark session in `tests/unit/dab/test_genie_usage.py`; the merge write is the shared `MergeTable` path |
| Triage log rows and benchmark history rows | not run live | both are local files; proven offline with temporary files |

## Cleanup

The dashboard was trashed with `lakeview.trash`, and the space with `genie.trash_space` in a `finally` block. A space
listing afterwards held no space with the probe title. The probe script lived in a temporary scratch directory and is
not part of the repository.
