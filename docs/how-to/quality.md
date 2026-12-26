---
type: how-to
title: "Comparing data and checking quality"
description: "How to compare data and check quality with offline plans and bounded samples."
resource: "src/bricksmith/quality/**"
timestamp: "2026-12-26T04:00:00-03:00"
audience: both
authority: current
---

# Comparing data and checking quality

Everything is planned offline and only counts and bounded samples leave the cluster.

## Compare two datasets

```python
from bricksmith.quality import Tolerance, compare, plan_for_frames

plan = plan_for_frames(before, after, ["id"], exclude=["loaded_at"], tolerances={"amount": Tolerance(absolute=0.01)})
print(plan.to_json())  # columns, tolerances and diagnostics for anything not compared
report = compare(before, after, plan, sample_limit=5)  # samples only when a limit is given
```

`plan_comparison(left_schema, right_schema, keys)` does the same from `{column: type}` mappings, and
`compare_rows` runs a plan over lists of dict rows (small local data and tests). Two values match when
`|l - r| <= max(absolute, relative * max(|l|, |r|))`; the boundary is inclusive. Nulls are equal to nulls.
Maps, binaries and similar types are reported as `unsupported_type` diagnostics, never skipped silently.

### Numeric severity (opt-in)

```python
report = compare(before, after, plan, sample_limit=5, numeric_severity=True)
```

By default a comparison reports mismatch counts and key-ordered samples, and nothing else changes. With
`numeric_severity=True` each numeric column gets `max_abs_deviation`, the largest finite `|l - r|` among its
mismatches (null when no mismatch is eligible, never zero for "nothing"), and, only with an explicit
`sample_limit`, its mismatch samples are ordered by largest deviation, ties by key ascending, each carrying
`abs_deviation`. Pairs with a null, non-numeric, bool, NaN or infinite operand, or a non-finite difference, keep
their mismatch count but are excluded from the maximum and ranked last. Floating columns use the double
difference; integer and `DECIMAL` columns are exact, including `DECIMAL(38,s)` and any pair whose common type
would need more than 38 digits, so nothing is refused from the declared types. Only a mismatching row whose actual
exact deviation needs more than 38 digits (integer digits plus fractional digits, trailing zeros dropped) raises
`QualityError` naming the column, in both engines, instead of rounding or falling back to double; this holds for
every `DECIMAL(38,s)` scale, `s` up to 38. Values are plain decimal strings with trailing zeros removed. Matching pairs, including
those inside a tolerance, are never sampled. Reports without the option serialize exactly as before and old
reports still load.

Duplicate or null keys make the report `invalid` (no value comparison, never a one-to-one result).

### Mismatch breakdown (opt-in)

```python
report = compare(before, after, plan, breakdown_limit=10)
for group in report.column_breakdown("status", 5):
    print(group.left, group.right, group.delta, group.count, group.sample_keys)
```

A mismatch count says how many rows differ; the breakdown says how. With `breakdown_limit=n` each compared
column's mismatching rows are grouped by their `(left, right)` value pair and the `n` most frequent groups are
kept, ordered by count descending, then by left and right value ascending (nulls first, NaN last). Each group
carries `left`, `right`, `delta` (the signed `right - left` as a plain decimal string for numeric pairs, null for
non-numeric, null, NaN or infinite operands), `count` and up to three `sample_keys`, smallest first. All NaN values
fall in one group, and `-0.0` equals `0.0`. `report.column_breakdown(column, limit)` reads the stored groups:
`limit` defaults to `breakdown_limit` and may not exceed it, a column without mismatches returns `()`, and a
column that is not compared or a report run without the option raises `QualityError`. On Spark the grouping runs
remotely and only the kept groups and their sample keys are collected; both engines return identical groups.
Reports without the option serialize exactly as before.

## Checks

```python
from bricksmith.quality import Check, require_check
from bricksmith.tasks import Task


class CheckOrders(Task):
    def run(self, ctx):
        orders = ctx.read("orders")
        require_check(Check.grain("id"), orders)
        require_check(Check.accepted_values("status", ["open", "closed"]), orders)
```

Kinds (constructors): `Check.grain`, `Check.cardinality`, `Check.not_null` (kind `nullability`), `Check.accepted_values`, `Check.completeness`, `Check.freshness` (its `max_age_seconds` must be a finite, non-negative number; NaN, infinity and negatives raise `QualityError`). `run_check`
returns `passed`, `failed` or `unavailable` (with a reason) instead of raising; `require_check` raises
unless passed. As write conditions, put the text of `condition_sql(Check.not_null("id"))` in a table's
`input_checks` or `target_checks` attribute (`relation=` names the target for dataset-level checks); the
attributes are literals, so write the rendered SQL, not the call.

With `Check.cardinality(..., require_match=True)`, a data row with a null in any key column counts as unmatched and fails the check, since a null key can never match.

## Regression gate

```bash
bricksmith quality compare --left c.s.before --right c.s.after --key id --tolerance amount=abs:0.01 --json
bricksmith quality check --table c.s.orders --checks checks.toml --report-out report.json
```

Exit code 0 means pass, 4 means the gate failed. `--policy policy.json` sets thresholds
(`max_missing_keys`, `max_extra_keys`, `max_differing_rows`, `max_differing_ratio`, `allow_unavailable`).
The JSON report is stable and carries a fingerprint, so the same inputs give identical reports.
Checks files are JSON lists or TOML `[[check]]` tables with `kind`, `columns` and the kind's options.

## Numbers contract

A numbers contract ties each published measure to a check query at the source. Each measure declares its
periods, a tolerance and two sides, `published` (what the dashboard or report shows) and `check` (the same number
computed from the source). Each side names the tables it reads and a query that returns `period` and `value`:

```toml
name = "sales panel"

[[measure]]
name = "revenue"
periods = ["2026-01", "2026-02"]
tolerance = { absolute = 0.01, relative = 0.0 }   # default: exact

[measure.published]
tables = { panel = "main.serve.revenue_panel" }
query = "SELECT period, total AS value FROM {panel} WHERE period IN ({periods})"

[measure.check]
tables = { sales = "main.raw.sales" }
query = "SELECT period, sum(amount) AS value FROM {sales} WHERE period IN ({periods}) GROUP BY period"
```

```bash
bricksmith quality numbers --contract numbers.toml --evidence-dir evidence --report-out gate.json
```

Before any query runs, every table of both sides is pinned to its current Delta version and `{alias}` becomes
`` `catalog`.`schema`.`table` VERSION AS OF n ``; `{periods}` becomes the declared periods as SQL literals. A
period matches when `|published - check| <= max(absolute, relative * max(|published|, |check|))`, computed exactly in decimals. A measure
answers:

- `passed`: every declared period has exactly one finite value on each side, within the tolerance;
- `failed`: a period is outside the tolerance, missing or repeated on a side, or null (the reason names it);
- `unavailable` (not verified): a table cannot be pinned (a view or a missing table; declare the Delta tables it
  reads), a query failed or its result has no `period` and `value` columns. It is never read as passed.

Rows for periods the contract does not declare are ignored. An unknown placeholder, an alias the query never
uses, a repeated measure or period, or a bad table name is refused offline when the contract loads (JSON
contracts use `name` and a `measures` list of the same fields).

The evidence is versioned and stable: it names the contract (and its fingerprint), and per measure the status, the
reason, the tolerance, the table versions both sides were pinned to and each period's values, difference and
allowance, with a fingerprint over the whole body. `--evidence-dir` stores it as
`<dir>/<contract>/<fingerprint>.json`; `NumbersEvidence.from_dict` rejects a tampered file. The command reads
tables only and exits like the other gates: 0 pass, 4 fail; an unavailable measure fails unless
`--allow-unavailable`, and is reported as unavailable either way. From Python, `evaluate_contract(source, contract)`
takes any source with `version(table)` and `rows(sql)` (`SparkNumbersSource(spark)` for a session), and
`evidence.to_check_results()` feeds `build_regression_report`, which is how a publication gate consumes it.

## Publication gate

After a [staged run](running.md#staged-runs) the gate decides whether the staged tables may be published. It combines
three things you already have, declared per table or per group of tables: the quality checks, the
[stability](stability.md) light and the [numbers contract](#numbers-contract). It reads staging tables only and
changes nothing in the workspace.

```toml
name = "sales"

[[gate]]
name = "orders"                     # a gate with one table; several tables form a group
tables = ["core.sales.orders"]      # consumed names; the staging names come from [staging] (or --output)
stability = "yellow"                # the worst light allowed: "green" or "yellow"; red never passes
numbers = "numbers.toml"            # a numbers contract, path relative to this file

[[gate.check]]
kind = "nullability"
columns = ["id"]
```

```bash
bricksmith quality gate --declaration gate.toml --report-out gate-report.json
```

Groups are declared freely: any set of tables can share a gate, and a table belongs to at most one. Outputs of the
run that no gate names form the default group of all outputs and are *not verified* ("no gate declared"), so a
forgotten table never passes silently. `--output CONSUMED=STAGING` (repeatable) names the staged outputs of a run
explicitly instead of deriving them from `[staging]`; `--project` points at the project root.

Each table gets one verdict:

- `passed`: every requirement of its gate passed;
- `failed`: a check failed, the light is above the allowed one, or a numbers measure is outside its tolerance;
- `not_verified`: something could not be checked: the staged table cannot be read, a check lacks a column, the
  stability light cannot be read (no results for the dataset, or none that an `accepted` mark leaves in), a measure
  cannot be pinned, or no gate is declared. It is never read as passed.

The gate is `held` (exit 4) when any table failed, or when any is not verified unless `--allow-unverified` is given;
the report still lists the not-verified tables either way. Otherwise it is `publishable` (exit 0).

The stability light is read for the dataset named by the staged table (override it with `stability_dataset`) from the
`results` table given with `--stability-results`: only the latest judged period counts, results held out by an
`accepted` mark are ignored, and the worst status wins. Numbers evidence is evaluated once per gate and attributed to
each of its tables, naming the table versions both sides were pinned to. Without a stability results table or with a
dataset it does not hold, the light is not verified.

`--report-out` writes the stable JSON report (no timestamps, with a fingerprint that `GateReport.from_dict` checks).
From Python: `load_gate_declaration`, `evaluate_gate(declaration, outputs, source, numbers_source)`, with any source
that offers `data(table)` and `light(dataset)` (`SparkGateSource` in `bricksmith.quality.gate_sources` for a session).
Holding a run, releasing it and publishing the staged tables are separate steps that read this report.

## Compare a code change on identical frozen inputs

```bash
bricksmith quality counterfactual --task main.sales.totals --rev-a main --rev-b HEAD --period 2026-11-03 \
  --report-out gate.json --json
```

Both Git revisions of the project are exported read-only (`git archive`) into a temporary directory, and the
one task (no upstream or downstream) runs at each, A then B, with the same context and reference date
(`--period`). Every table either revision binds as a read is frozen once, before both runs: pinned at its
current Delta version when it has one, otherwise read once and materialized (`localCheckpoint`), so both runs
see identical data even if the live table changes meanwhile. A read of anything else fails the run.

Writes are captured, never applied: the command changes nothing in the workspace. Each output is compared A
against B on its declared `primary_key` (`--key` overrides it; a target with neither is refused) with the same
`--tolerance`, `--default-abs`, `--default-rel`, `--policy` and `--sample-limit` options as `quality compare`.
What is compared is what each revision writes (the data passed to `ctx.write`), not the table after a merge;
an output only one revision wrote fails the gate. The exit code is the gate's (0 pass, 4 fail), or 5 when a
revision's run failed. `--report-out` writes the regression report `RegressionReport.from_dict` reads.

Both sides are commits: commit (or make a work-in-progress commit of) an uncommitted change first. A large
non-Delta input is held in memory once; prefer Delta inputs, which are pinned by version instead. From Python,
`bricksmith.quality.counterfactual.run_counterfactual` does the same with any table I/O and versioned store.

## Information-quality measures

Two measures describe how good the information a project delivers is, beyond whether its checks pass. Both read local
files, never a workspace, and both appear on the portal's [Quality panel](portal.md#quality-panel).

**First published against revised, per table.** Each time a table publishes the value a project tracks for a period
(a total, a row count: the project chooses), record it in a JSON revision ledger with the table version recorded at
publication:

```python
from pathlib import Path
from bricksmith.quality.measures import read_revisions, record_revision

ledger = Path("quality/revisions.json")
record_revision(ledger, "main.sales.totals", "2026-11", 1250.0, version=42)  # preview: returns the row
record_revision(ledger, "main.sales.totals", "2026-11", 1250.0, version=42, apply=True)  # appends it
report = read_revisions(ledger)
```

Per table and period, the first row (by date, then version) is the **first-published** value and the last is the
**revised** one. The report gives both, the deviation `revised - first`, the relative deviation over `|first|` (none
when the first value is zero) and the number of revisions; per table, how many periods were revised and the largest
relative deviation. An unreadable row is counted, never measured. A file that exists but is not a JSON list is refused,
never overwritten.

**Deadline, delay and cause, per delivery.** A delivery is a period whose [milestone](running.md) marks it done.
Declare each one with its deadline and, when it is late, the cause, so the reason is reviewed with the change:

```python
from bricksmith.quality.measures import Delivery, deliveries

states = deliveries([Delivery("2026-11", "published", deadline, cause="")], ledger_entries)
```

Only a standing declaration delivers (an undone one does not). A delivery is `on_time` (declared on or before the
deadline), `late` (after it, with `delay_days`), `pending` (not declared, deadline ahead) or `overdue` (not declared,
deadline passed, with the days since). A `late` or `overdue` delivery with no cause is flagged `uncaused`. The day of
a delivery is the [local day](#days-and-rows-that-cannot-be-read) of its milestone declaration. `read_milestones(path)` reads entries from a JSON list of entries or from the
output of `bricksmith milestone status --json`; a file that holds neither is an error naming its path, and
`milestone_entries(path)` also returns how many entries could not be read. On the Quality screen every delivery then reads
*not measured*, with the reason, because a missing entry would look like a missed deadline. An outcomes ledger that cannot
be parsed makes the evidence it holds (every kind but `document`) *unread*, which is neither a pass nor a gap.

## Days and rows that cannot be read

**One day rule.** "Today" and every instant turned into a day are the local day of the process that reads: the deadline
of a dataset or a delivery, the age of a pass, a delivery's date, a document's date, the day `record_revision` writes
and the `at` of a ledger row. It is the same on the portal and in your own code. A deadline is a calendar day with no
zone; an `at` with an offset (`2026-12-05T01:00:00Z`) falls on the local day of that instant, and one without an offset
keeps the date it has. `evaluate` and `deliveries` still take another day as `today`.

**The outcomes ledger.** Its rows are `{"ref": "...", "status": "pass"|"fail", "at": ...}`, `at` being a date, an
instant or left out. Of two rows of one `ref` on the same day, the one further down the file counts. A row cannot be
read when it is not such a table, has no `ref`, has another `status`, or has an `at` that is neither a date nor an
instant. Such rows are counted: the Quality summary says how many and the grid says it beside the ledger file.

A row that cannot be read may be the newest outcome of the `ref` it names. When the newest outcome that was read is a
failure, the evidence stays `failing`: the reason also says how many rows for it could not be read, it is a gap, the
summary is `critical` and a spec can be opened for it. Otherwise (a pass, a stale pass, or no outcome that could be
read) it reads `unread` (not known): neither proven nor stale is known, it is not counted as a gap and no spec is
offered for it. A `document` is judged by its file alone, whatever the ledger holds. A row with no `ref` belongs to no
evidence: it is only counted, and keeps the summary from `ok`. In code,
`ledger_probe(declaration, project).unreadable` is the count.
