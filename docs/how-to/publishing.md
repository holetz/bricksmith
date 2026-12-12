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

## History retention

A rollback restores a version, and a version whose files were cleaned up cannot be restored. Declare the shortest
history a destination may keep:

```toml
[publish]
min_retention_days = 7
```

With it, `--apply` refuses before any swap when an existing destination keeps its history for less, or when its
retention cannot be read, naming each table. A destination that does not exist yet is not checked. On Delta the
retention is the shorter of `delta.logRetentionDuration` (default 30 days) and `delta.deletedFileRetentionDuration`
(default 7 days), read from the table properties. Raise a table's retention first, for example with
`ALTER TABLE ... SET TBLPROPERTIES`. Without the declaration nothing is checked.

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

`previous_version` is `null` for a destination that did not exist; `published_version` is the version the swap produced
(a rollback compares it with the table's current version). Keep the record: it is what [`publish rollback`](#rolling-back-a-published-group) reads to undo the group.

## Rolling back a published group

`publish rollback` returns every table of a published group to the version its publish record holds, in one command.
Keep the record `--out` wrote:

```bash
bricksmith publish rollback publish.json                       # preview; changes nothing
bricksmith publish rollback publish.json --apply               # restore the group
bricksmith publish rollback publish.json --out rolled.json --apply   # keep the original record
```

- The preview lists each destination, newest first, with the statement that would undo it, and what it leaves alone.
- With `--apply`, destinations `published` are restored to their `previous_version` (`RESTORE TABLE ... TO VERSION AS
  OF`), and a destination that did not exist before is dropped. A restore that fails is recorded as `undo_failed`
  with the statement to finish it by hand, the rest still run, and the exit code is 5.
- The updated record is written after every change (to the given record unless `--out` names another file), so run
  `publish rollback` again on a `rollback_incomplete` record to retry only the `undo_failed` tables.
- A destination whose current version is not the `published_version` was changed after the publication (a later
  publish or write), and restoring it would discard that data. The preview marks it `DRIFTED` and `--apply` refuses the
  whole rollback, restoring nothing, unless you add `--force`. A record written before `published_version` existed
  has nothing to compare with and is refused the same way; `--force` rolls it back after you have checked the tables.
- A record that is already `rolled_back`, one still `publishing` (a process died midway; its states are unknown, so
  inspect the tables first) or a file that is not a publish record is refused.
- A protected deploy target needs a declared origin, as for publishing. The record carries no protected flag, so no
  per-table grant is asked.
- Rolling back restores table state only: rows consumers wrote after publication are lost with it, and downstream
  consumers are not rolled back.

## Protection

- A destination whose task target is `protected` needs `--authorize <consumed>:publish`; the preview marks each one.
- Publishing to a protected deploy target needs a declared origin, exactly like a run (see
  [running](running.md)).

## Holding a run

A group the [publication gate](quality.md#publication-gate) did not pass is **held**, which is not a failed run: it
exits 4 (the gate's own code), while a failed publication exits 5. Pass the gate's report and a hold file:

```bash
bricksmith quality gate --declaration gate.toml --report-out gate-report.json
bricksmith publish --plan staged.json --report run.json --gate-report gate-report.json --hold hold.json \
  --notify notices.jsonl --apply
```

- Only the tables of the chosen group are judged. A table fails the group when it `failed`, when it is `not_verified`
  (unless the gate ran with `--allow-unverified`), or when the gate report has no verdict for it. A failing table
  outside the group does not hold it.
- A group that passes publishes exactly as described above, and no hold file is written.
- A held group writes the **hold record** (`--hold`): the plan and gate-report fingerprints, the group, every held
  table with its status and the reasons of each item that did not pass, and the state `held`. It prints the notice and
  appends it to `--notify` as a JSON line; from Python, a `Notifier` (`bricksmith.publish.hold`) delivers it to chat or
  mail. The staging tables stay exactly as they are, and nothing is published. Without `--apply` the command previews
  the same notice and writes and sends nothing.
- Running it again while the hold is `held` stops again (exit 4) and sends no second notice.

### Release

```bash
bricksmith publish release --hold hold.json --by "Ana Souza" --reason "late feed, checked by hand"
bricksmith publish --plan staged.json --report run.json --gate-report gate-report.json --hold hold.json --apply
```

`release` records who released the group, why and when; both `--by` and `--reason` are required and must not be
blank, and only a `held` group can be released. It publishes nothing and nothing releases automatically: the group
publishes with the next `publish --apply`, which goes past a failing gate only when the hold is `released` and was
written for the same staged plan, group and gate report. A changed gate report needs a new hold and a new release.
After a successful publication the hold becomes `published`; after a rolled-back one it stays `released`.

### Discard

```bash
bricksmith publish discard --hold hold.json --by "Ana Souza" --reason "the feed was wrong"            # preview
bricksmith publish discard --hold hold.json --by "Ana Souza" --reason "the feed was wrong" --apply
```

`discard` drops the group's staging tables (only the staging names recorded in the hold, never a consumed table) and
marks the hold `discarded`; a discarded group cannot be released or published. It previews unless `--apply`, needs the
deploy target's declared origin like a swap, and uses `DROP TABLE IF EXISTS`, so a discard interrupted midway is
finished by running it again. A `published` group cannot be discarded.

### Limits of the record

The person is the text given to `--by`: bricksmith records it and does not authenticate it. The hold is a file, so
whoever can write it can edit it; publication checks its state and fingerprints, not a signature. Keep it where the
run's other artifacts are kept and review releases there.

## Atomicity limits

- The platform has no transaction across tables. Between the first and the last swap, consumers may read a mix of
  new and old tables; the window is as long as the swaps take.
- A deep-clone swap copies the data, so publishing a large group takes about as long as copying it.
- The undo covers every failure the process sees. A process that is killed midway undoes nothing by itself; the
  record written before the first swap holds the versions to restore.
- A consumed table without table history (a view) has no version to return to and is refused as a destination.
- Restoring a version needs that version's files: table history must be retained at least as long as a rollback may be
  wanted; `[publish] min_retention_days` makes publication check it.

## On the workspace

Staged runs, hold, release, discard, the all-or-back swap, rollback and the retention guard were proven on Databricks
Free Edition serverless ([evidence](../project/evidence/staged-publication-free.md)):

- `DEEP CLONE`, `RESTORE TABLE ... TO VERSION AS OF` and the Delta retention table properties all run there.
- A swap and a restore are each a new table version, so an undone or rolled-back table holds its earlier content at a
  newer version number than the one recorded. Compare content, not version numbers, when checking an undo.
- What concurrent readers see during the swap window, and corporate-only features, were not proven there.
