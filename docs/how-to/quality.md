---
type: how-to
title: "Comparing data and checking quality"
description: "How to compare data and check quality with offline plans and bounded samples."
resource: "src/bricksmith/quality/**"
timestamp: "2026-12-06T21:10:00-03:00"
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
period matches when `|published - check| <= max(absolute, relative * max(|published|, |check|))`. A measure
answers:

- `passed`: every declared period has exactly one finite value on each side, within the tolerance;
- `failed`: a period is outside the tolerance, missing or repeated on a side, or null (the reason names it);
- `unavailable` (not verified): a table cannot be pinned (a view or a missing table; declare the Delta tables it
  reads) or a query failed. It is never read as passed.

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
