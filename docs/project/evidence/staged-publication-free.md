---
type: project
title: "Staged publication evidence: free environment"
description: "Remote test evidence for staged runs, the publication gate's hold, release, discard, the all-or-back swap, rollback and the retention guard (spec 384, epic 378) on the free Databricks environment."
resource: "tests/remote/test_publish_staged.py"
timestamp: "2026-12-07T09:44:00-03:00"
audience: both
authority: current
---

# Staged publication evidence: free environment

- Date: 2026-12-07
- Environment: `free` (named profile, serverless); workspace host, profile and identity are
  intentionally not recorded (`<free-workspace-host>`)
- Versions: Python 3.12, current `databricks-sdk` of the lockfile
- System under test: the shipped commands driven through `bricksmith.cli.main` on `--env free` (`run plan --stage`,
  the run entrypoint on the staged plan, `quality gate`, `publish`, `publish release`, `publish discard`,
  `publish rollback`) with the real `SparkPublisher` and `SparkTableIO`. The project is synthetic and written at test
  time: two `OverwriteTable` tasks (`raw_orders` and `order_totals`, which reads it) in a test-owned schema, staged
  into `<schema>_staging`. Each consumed table is seeded with two Delta versions before the run.

## Commands and results

| Proof | Command | Result |
|---|---|---|
| Whole module, once | `BRICKSMITH_RUN_REMOTE_TESTS=true BRICKSMITH_TEST_ENV=free uv run pytest tests/remote/test_publish_staged.py -v --durations=0` | 6 passed in 352 s (about 40 to 55 s per scenario, plus 8 to 20 s set-up) |

## Scenario states

| # | Scenario | State | Note |
|---|---|---|---|
| 1 | A staged run leaves the consumed tables alone | passed | consumed rows and Delta versions unchanged; staging tables hold the new rows |
| 2 | A failing gate holds the group; release, then publish | passed | `publish --apply` exits 4, hold `held`, one notice, staging untouched, nothing published; `publish release --by --reason` then `publish --apply` publishes; hold ends `published`; notices `held`, `released`, `published` |
| 3 | An injected failure on the second swap undoes the group | passed | exit 5, record `rolled_back` with the injected error; first destination `restored` (`RESTORE TABLE ... TO VERSION AS OF`), second `unchanged`; recorded previous versions equal the seeded ones; consumed rows equal the seed |
| 4 | Rollback of a published group | passed | `publish rollback RECORD --apply` restores the existing table to its recorded version and drops the one that did not exist before (`previous_version` `null`); record `rolled_back` |
| 5 | Discard of a held group | passed | both staging tables dropped, hold `discarded`, consumed rows and versions unchanged |
| 6 | Retention guard | passed | `delta.deletedFileRetentionDuration = 'interval 1 days'` on one table and `[publish] min_retention_days = 2`: `publish --apply` exits 4 before any swap, names that table as `(1 days)` from `SHOW TBLPROPERTIES`, does not name the table on Delta defaults, writes no record and changes no table |

## Platform findings

- `CREATE OR REPLACE TABLE ... DEEP CLONE`, `RESTORE TABLE ... TO VERSION AS OF`, `DESCRIBE HISTORY`,
  `SHOW TBLPROPERTIES` and `ALTER TABLE ... SET TBLPROPERTIES` on the Delta retention properties all run on Free
  Edition serverless; nothing had to be recorded unproven for lack of a statement.
- A swap and a restore each add a Delta version: after an undo the table holds the seeded content at a newer version
  than the one recorded, which is what the record's `previous_version` is for.
- The run logs a warning that `spark.databricks.delta.commitInfo.userMetadata` is not available on serverless;
  provenance is kept in table properties only. It does not affect publication.

## Defects found

None. No fix to the publication, hold, gate or rollback code was needed.

## What stays unproven

- What concurrent readers see during the swap window (the documented mix of old and new tables).
- A process killed between swaps: not run; offline tests prove only that a record left `publishing` is refused by
  `publish rollback`.
- Protected destinations and declared origins, `--drop-staging`, named `[publish.groups]` and a gate driven by a
  stability light or a numbers contract on the workspace: proven offline only.
- Corporate-only features and any workspace other than the free one.
- Large groups: the deep-clone copy time was observed only on tables of a few rows.

## Cleanup

Every scenario used a test-owned schema and its `_staging` sibling; both fixtures removed their schema with
verification and reported no leftovers. A listing of the catalog after the run found no schema created by this proof.
It did find one older `bricksmith_ci_*` schema created on 2026-11-24 with model-monitoring tables, left by an
earlier, unrelated proof; this proof did not create it and did not delete it.
