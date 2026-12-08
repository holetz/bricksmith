---
type: project
title: "Durable task queue evidence: free environment"
description: "Remote test evidence for the durable task queue on a Unity Catalog table through a SQL warehouse and Spark Connect (spec 420, epic 415) on the free Databricks environment."
resource: "tests/remote/test_task_queue.py"
timestamp: "2026-12-07T17:25:00-03:00"
audience: both
authority: current
---

# Durable task queue evidence: free environment

- Date: 2026-12-07
- Environment: `free` (named profile, serverless); workspace host, profile and identity are
  intentionally not recorded (`<free-workspace-host>`)
- Versions: Python 3.12, `databricks-sdk` 0.171.0, `databricks-connect` 18.3.9, Databricks CLI 1.22.1
- System under test: `DeltaQueueStore` (`bricksmith.runner.queue_delta`) on a Unity Catalog managed Delta table
  `<catalog>.<test schema>.task_queue`, with `freeze_plan`, `run_worker` and `queue_report`
  (`bricksmith.runner.queue`). Two statement runners reach the table: `SqlRunner` on a serverless SQL warehouse of
  the workspace, and `SparkStatements` over the context's Databricks Connect serverless session. The workers are
  separate local Python processes; the synthetic tasks only append a line to a local log, so executions are counted
  and nothing else is written to the workspace. The schema is test-owned and removed afterwards.

## Commands and results

| Proof | Command | Result |
|---|---|---|
| Whole module | `BRICKSMITH_RUN_REMOTE_TESTS=true BRICKSMITH_TEST_ENV=free uv run pytest tests/remote/test_task_queue.py -q -rs` | 2 passed in 203 s; no `UNPROVEN` warning (Spark Connect opened) |

## Scenario states

| # | Scenario | State | Note |
|---|---|---|---|
| 1 | Concurrent claims through the warehouse and Spark Connect | passed | plan `a`, `b`, `c` after `a`, `d` after `b` and `c`, frozen through the warehouse; one worker per runner at the same time, lease 60 s; each task ran exactly once, `a` first and `d` after `b` and `c`; every row `succeeded` with one claim and no suspect flag; `queue_report` ok |
| 2 | Takeover after a killed worker, and fencing | passed | a Spark Connect worker claimed the held task `slow` (lease 30 s) and its process group was killed; a warehouse worker took the row over after the lease expired (`claims` 2, `reclaims` 1, not suspect), ran `slow` and `z`; the log shows `a, slow, slow, z`. A `renew` and a `finish` with the dead worker's token changed nothing (state, owner, token and `updated` kept); `queue_report` ok |
| — | Cleanup | passed | `test_schema` dropped the schema with its queue table and reported no leftovers |

## Defects found

- Through a SQL warehouse every row read as `suspect`: the Statement Execution API returns each value as a string,
  and the row reader turned `"false"` into `True`, which would refuse every takeover and fail a lost claim as
  `suspect_lost`. Fixed in this spec (task 1.2) by parsing the flag; a unit test over string rows covers it.

## Not proven here

- Workers running as Databricks jobs (here they are local processes reaching the workspace); a workspace-hosted
  worker exercises the same store and statements.
- Classic clusters and corporate-only features; the free tier offers serverless compute only.
