---
type: how-to
title: "Publishing a staged run"
description: "How to publish the tables of a staged run to their consumed names as one group, together or not at all, with the previous versions recorded first and every swap undone when one fails."
resource: "src/bricksmith/publish/**"
timestamp: "2026-12-06T22:00:00-03:00"
audience: both
authority: current
---

# Publishing a staged run

A [staged run](running.md#staged-runs) leaves every consumed table as it was and writes staging tables instead.
`bricksmith publish` moves a group of those staging tables onto their consumed names together: the version of every
destination is recorded first, the tables are swapped one by one, and if any swap fails every swap already made is
undone. The contract is **all or back**.

```bash
bricksmith run plan  --task '*.daily_orders' --stage --out staged.json
bricksmith run apply --plan staged.json --report run.json

bricksmith publish --plan staged.json --report run.json                    # preview; changes nothing
bricksmith publish --plan staged.json --report run.json --out publish.json --apply
```

## What publishes

- `--plan` is the staged plan the run applied. Every table a running task wrote to a staging name is a candidate,
  in plan order; a plan without staged tables is refused.
- `--report` is the run report of that plan (`run apply --report`). When given, every task that wrote a member of the
  group must have succeeded, otherwise nothing publishes. A report of another plan or of a dry run is refused.
- The staging rule recorded in the plan must still be the project's `[staging]`; a changed rule makes the plan stale.
- Without `--group`, the group is every staged table of the run. A project declares other groups freely:

```toml
[publish.groups]
daily = ["main.sales.*", "*.daily_totals"]   # fnmatch patterns on the consumed name or the logical name
```

`--group daily` publishes only the staged tables a pattern matches. An undeclared group, or one that matches no staged
table of the run, is refused.

## Preview and apply

Without `--apply` the command prints the group and, for each destination, the consumed name, the staging name, the
current version (`absent` when the table does not exist yet) and the task that wrote it. It changes nothing.

With `--apply`:

1. Every staging table must exist and every existing destination must have a table version to return to; otherwise
   nothing changes.
2. The **publish record** is built with each destination's previous version and written to `--out` before the first
   swap, then again after every change, so a process that dies midway still leaves the versions to restore.
3. The tables are swapped in plan order. On Delta a swap is
   `CREATE OR REPLACE TABLE <consumed> DEEP CLONE <staging>`: a new version of the consumed table that keeps its
   history.
4. When a swap fails, every destination already published, and the failing one when its version moved, is undone in
   reverse order: `RESTORE TABLE <consumed> TO VERSION AS OF <previous>`, or `DROP TABLE IF EXISTS <consumed>` for a
   table that did not exist before. Tables never reached stay `unchanged`.

The summary lists each destination with its state and the outcome:

| Outcome | Meaning | Exit code |
| --- | --- | --- |
| `published` | every destination now holds its staging content | 0 |
| `rolled_back` | a swap failed; every destination is back at its previous version | 5 |
| `rollback_incomplete` | a swap failed and an undo failed too; the record names each `undo_failed` table and the statement to finish it by hand | 5 |

`--drop-staging` drops the staging tables once every swap succeeded. A drop that fails is noted in the record and
undoes nothing; by default staging tables stay, and the next staged run replaces them.

## The publish record

```json
{
  "destinations": [
    {"consumed": "main.sales.orders", "previous_version": 41, "staging": "main.sales_staging.orders",
     "state": "published", "task_id": "main.sales.orders"}
  ],
  "group": "all",
  "outcome": "published",
  "plan_fingerprint": "…",
  "version": 1
}
```

`previous_version` is `null` for a destination that did not exist. Keep the record: it is what a later rollback of the
group reads.

## Protection

- A destination whose task target is `protected` needs `--authorize <consumed>:publish`; the preview marks each one.
- Publishing to a protected deploy target needs a declared origin, exactly like a run (see
  [running](running.md)).

## Atomicity limits

- The platform has no transaction across tables. Between the first and the last swap, consumers may read a mix of
  new and old tables; the window is as long as the swaps take.
- A deep-clone swap copies the data, so publishing a large group takes about as long as copying it.
- The undo covers every failure the process sees. A process that is killed midway undoes nothing by itself; the
  record written before the first swap holds the versions to restore.
- A consumed table without table history (a view) has no version to return to and is refused as a destination.
- Restoring a version needs that version's files: table history must be retained at least as long as a rollback may be
  wanted.
