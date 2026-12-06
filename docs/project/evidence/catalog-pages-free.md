---
type: project
title: "Catalog live detail evidence: free environment"
description: "Remote test evidence for the metadata-only table detail read behind catalog render --live (spec 304) on the free Databricks environment."
resource: "tests/remote/test_catalog_live.py"
timestamp: "2026-12-06T11:00:00-03:00"
audience: both
authority: current
---

# Catalog live detail evidence: free environment

- Date: 2026-12-06
- Environment: `free` (named profile, serverless); workspace host, profile and identity are
  intentionally not recorded (`<free-workspace-host>`)
- Versions: Python 3.12, current `databricks-sdk` of the lockfile

## Commands and results

| Proof | Command | Result |
|---|---|---|
| `DESCRIBE DETAIL` reader on a partitioned Delta table | `BRICKSMITH_TEST_ENV=free BRICKSMITH_RUN_REMOTE_TESTS=true uv run --group remote pytest tests/remote/test_catalog_live.py -q` | 1 passed (about 59 s) |
| Offline contract (pages, CLI, live wiring with a fake session) | `uv run pytest tests/unit/catalogdocs -q` | passed |

## Scenario states

| Scenario | State | Note |
|---|---|---|
| Size, file count and partition columns of a two-partition table | passed | partition columns `("day",)`, at least two files, size above zero |
| A missing table is left out of the details | passed | |
| Only metadata statements are issued | passed offline | a fake session records every statement: only `DESCRIBE DETAIL` and `DESCRIBE HISTORY` |
| `catalog render --live --pages` end to end on the workspace | not run | the reader is proven live and the CLI wiring offline; the end-to-end run needs a deployed project's tables |
| Catalog Explorer links resolve in the workspace UI | unproven | links follow the documented `explore/data/<catalog>/<schema>/<table>` path; opening them needs a browser session |

## Cleanup

The test dropped its table in `finally`, and the test-owned schema fixture removed the schema with
verification (no leftovers reported).
