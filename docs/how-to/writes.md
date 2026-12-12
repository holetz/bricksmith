---
type: how-to
title: "Writing tables from tasks"
description: "How to declare how a task output is written to Spark and Delta tables."
resource: "src/bricksmith/storage/**"
timestamp: "2026-11-30T01:00:00-03:00"
audience: both
authority: current
---

# Writing tables from tasks

A table task derives from one write strategy base. `build(self, ctx)` returns the frame; the base's
`run` checks it against `schema` (a missing column, a wrong type or an extra column fails) and hands it
to the Spark/Delta backend (`default_table_io`, Databricks Connect). Every write is planned and
reported before it mutates.

```python
from bricksmith.tasks import MergeTable


class Totals(MergeTable):
    keys = ("customer",)
    on_empty = "skip"
    schema = {"customer": "string", "amount": {"type": "bigint", "comment": "Sum of order amounts"}}

    def build(self, ctx):
        orders = ctx.read("orders")  # a DataFrame; reading never writes
        return orders.groupBy("customer").agg({"amount": "sum"}).withColumnRenamed("sum(amount)", "amount")
```

`schema` maps each column to a type string or to `{"type", "nullable", "comment", "tags", "registry"}` (`registry`
inherits the type and comment from the [column registry](registry.md#schema-columns-that-reference-the-registry)), in the
order of the table's columns. A table writes exactly one output. Overriding `run` is allowed when a
task needs more than build, check and write.

| Base | Result of a repeat run | Attributes |
|---|---|---|
| `OverwriteTable` | same table | `on_empty` |
| `StaticTable` | skipped once populated | `force` |
| `SliceTable` | only its slice changes (`REPLACE WHERE`) | `period` ([processing periods](#processing-periods)), `partitions` or `window`, else the `partition_by` values in the frame; `late_input` |
| `MergeTable` | upsert on keys | `keys`, `update_columns`, `window`, `late_input` |
| `AppendTable` | inserts absent keys only | `keys` (or `allow_duplicates = True`, not idempotent) |
| `Scd2Table` | unchanged input is a no-op | `keys`, `tracked`, `effective`, `late_input` |

Policies shared by every table: `on_empty` is `fail` (default), `skip` or `allow_empty`; `late_input` is
`fail` (default), `drop` or `accept`; `window` is `{"column", "start", "end"}` (start inclusive, end
exclusive). With `late_input = "drop"`, `on_empty` judges the input that is left after the late rows are dropped, so a delivery
that is entirely before `window.start` fails (or skips) instead of replacing the window with nothing. `input_checks` and `target_checks` are SQL boolean expressions checked before and after the
write ([quality](quality.md)); `evolution` and `maintenance` are the [schema evolution](schema-evolution.md)
policies. Protected outputs (`protected = True`) need their grant; the check happens before anything is
read or written. `require_inputs = False` and `optional_inputs = ("name", ...)` exempt a task, or single reads,
from the [input guard](operations.md#input-guard) that blocks a task whose inputs are missing or empty.

## Layout, description and constraints

Every table base takes the same layout and description attributes, independent of its strategy:

```python
class Orders(MergeTable):
    keys = ("order_id",)
    comment = "One row per order, merged daily"  # the table description
    schema = {
        "order_id": {"type": "bigint", "nullable": False, "comment": "Order identifier"},
        "order_date": "date",
        "amount": {"type": "decimal(12,2)", "comment": "Order total"},
    }
    primary_key = ("order_id",)
    checks = {"positive_amount": "amount >= 0"}  # name -> SQL boolean expression
    properties = {"quality.tier": "silver"}
    cluster_by = ("order_date",)  # or "auto"; or partition_by = ("order_date",)
```

- `partition_by` is the physical layout (`PARTITIONED BY`); `cluster_by` is liquid clustering, a column list or
  `"auto"` (`CLUSTER BY AUTO`). A table declares at most one of them; both is a declaration error. Columns they
  name must be in `schema`.
- `comment` is the table description; each column's `comment` in `schema` describes the column.
- `primary_key` and `checks` become table constraints and `properties` table properties. Only what you declare is
  managed: undeclared checks and properties on a live table are left alone.
- `foreign_keys` maps a constraint name to `{"columns", "references", "ref_columns"}`. `references` names another
  task's output, resolved like a read (a short name stays in the declaring task's schema), so the referenced table
  is produced first and each environment references its own physical table. `ref_columns` defaults to the
  referenced table's `primary_key` and must equal it; a referenced table without a primary key, or a mismatch, is
  an `invalid_foreign_key` graph error. A table cannot reference its own output. Unity Catalog key constraints are
  informational: they document the relationship and are not enforced on the data.

```python
class Customers(OverwriteTable):
    schema = {"customer_id": "bigint", "name": "string"}
    primary_key = ("customer_id",)


class Orders(MergeTable):
    keys = ("order_id",)
    schema = {"order_id": "bigint", "customer_id": "bigint"}
    primary_key = ("order_id",)
    foreign_keys = {"fk_orders_customer": {"columns": ["customer_id"], "references": "customers"}}
```

### Key and constraint enforcement

A declared `primary_key` is informational in Unity Catalog, so bricksmith enforces it on the input of every
table strategy. Before anything is created or changed, the write plan checks that no primary-key column is null
and that the key is unique in the input; a violation raises `WriteCheckError` and nothing is written. A strategy
that already checks the same columns as `keys` (merge, append, scd2, `replace_partitions`) does not repeat the
check; `overwrite` and `static_refresh` check no keys of their own, so the primary-key check always runs for them. An scd2 key that spans the generated history columns is not an input property and is not checked.

```python
class LegacyExtract(OverwriteTable):
    schema = {"id": "bigint", "v": "int"}
    primary_key = ("id",)
    enforce_primary_key = False  # opt this table out, for example while duplicates are being cleaned up
```

The [registry](registry.md)'s column `checks` and `not_null` are enforced the same way on every table the
registry declares; each one is a pre-write check in the plan. `run apply`, `model train --apply` and
`experiment run --apply` load the project's registry (`registry/columns.toml`, or the file `[registry]` names in
`bricksmith.toml`) and match each write to the registry table of the task's logical output name, so the checks
hold in every environment whatever the physical name. `enforce_registry_constraints = False` opts a table out; `[registry] writes = false` opts the
project out. Only the input is checked: rows already in the target are not re-read.

A missing table is created from the whole declaration in one write plan: a `CREATE TABLE` with the columns,
their types, nullability and comments, the table comment, the primary key (its columns are made `NOT NULL`), the
foreign keys, the properties and the `PARTITIONED BY` or `CLUSTER BY` clause, followed by one `ALTER TABLE ... ADD CONSTRAINT` per
check. Later changes, clustering and comment included, go through
[schema evolution](schema-evolution.md): with `evolution` declared (`{}` admits compatible changes), each run
migrates the live table to the declaration before it writes, so a first run and a later run converge on the same
table. Ownership, tags and grants are [governance](governance.md) attributes.

## Processing periods

A `SliceTable` with `period` computes its slice on every run: it replaces only the rows whose period column
holds the end of the task's period.

```python
from bricksmith.tasks import SliceTable


class PlanSpendMonthly(SliceTable):
    schema = {"plan": "string", "spend": "double", "closing_date": "date"}
    partition_by = "closing_date"
    period = "month_end"  # lag = 1 by default

    def build(self, ctx):
        from pyspark.sql import functions as f

        rows = ctx.read("customer_snapshots").where(f.col("snapshot_date") == ctx.period.key)
        totals = rows.groupBy("plan").agg(f.sum("spend").alias("spend"))
        return totals.withColumn("closing_date", f.lit(ctx.period.end))
```

- `period` is `day`, `week_end` (weeks run Monday to Sunday), `month_end`, `quarter_end` or `year_end`. A date
  belongs to the period that contains it, and the period is identified by its last day.
- `period_column` is the column that holds the period end. It defaults to the `partition_by` column when there is
  exactly one; a clustered or plain table names it. A partitioned period table is partitioned by that column alone.
  The column must be declared as `date` in `schema`; a `string` or `timestamp` column is refused at declaration.
- `lag` (default 1) is how many periods back a run without `--period` goes from today: on 2026-11-28 a
  `month_end` task with `lag = 1` writes 2026-10-31 (the last completed month), and `lag = 0` writes the current
  month, 2026-11-30.
- A run with `--period` uses that date for every period task, normalised to each task's period end, and does not
  apply `lag`. A range runs once per period; see [running](running.md#processing-periods).
- `period_start` (an ISO date, optional) is where the task's data begins. A plan for a period that ends before it is
  refused (`period_before_start`); the period that contains it is allowed. `period_start` needs `period`, and the
  [backfill controls](running.md#backfill-controls) (`--skip-present`, `--batch`, `run gaps`) respect it.
- `ctx.period` gives `start`, `end` (dates) and `key` (the ISO end date); it is `None` for tasks without `period`.

The write is `INSERT INTO ... REPLACE WHERE <period_column> = '<end>'`, created from the declaration when the
table is missing. Every built row must fall in that slice, and `on_empty` keeps its default `fail`, so an empty
upstream never wipes a period. A period table declares neither `partitions` nor `window`. The plan, dry-run and
run report show the resolved period of each task.

## Views, functions and metric views

`View`, `MaterializedView` and `SqlFunction` are recreated on every run from the SQL text `build`
returns; a function adds `params` (the SQL parameter list) and `returns`. `MetricView` has no `build`:
its body is rendered from `source`, `dimensions`, `measures`, `filter` and `joins`.
To source the view from another task's output, use `source_output = "orders"` (and `{"name", "output", "on"}`
for a join): the output is added to the task's reads and the run replaces it with the physical name of the
current environment, so catalog and schema mappings apply. Declare `source` or `source_output`, not both.

Discovery reads the SQL text without running it: the literal text `build` returns (a string, an f-string,
a concatenation, or a name bound to one) and a `MetricView`'s literal `source` and join `source`. Text computed
at run time is not analysed. From that text it extracts the tables after `FROM` and `JOIN` (comments, string
literals, CTE names and table functions are ignored) and compares them with the outputs of the project:

- `sql_undeclared_read` (error): the SQL reads another task's output that the task does not declare in
  `reads`, `external`, `state` or `after`. The graph still orders the two tasks, so the run is safe while you
  declare the read or switch to a placeholder. Tables no task produces are left alone.
- `sql_hardcoded_physical` (warning): the SQL spells an output by a name that the catalog and schema mappings
  change for a target, such as `dev_main.sales.orders`.
- `{{ref:<name>}}`: write the placeholder in the SQL text instead. `<name>` is an output (`orders`,
  `main.sales.orders`) or a single-output task. The run replaces it with the physical name of the current
  target, and the graph gets the data edge, so no `reads` entry is needed. An unknown name is `sql_unknown_ref`.
  Placeholders work in `build` text and in a `MetricView` `source` or join `source`, not in its `filter`.

```python
class OpenOrders(View):
    def build(self, ctx):
        return "SELECT * FROM {{ref:orders}} WHERE status = 'open'"
```

```python
from bricksmith.tasks import MetricView, SqlFunction, View


class OpenOrders(View):
    reads = "orders"

    def build(self, ctx):
        return "SELECT * FROM main.sales.orders WHERE status = 'open'"


class Net(SqlFunction):
    params = "amount DECIMAL(10,2)"
    returns = "DECIMAL(10,2)"

    def build(self, ctx):
        return "amount * 0.9"


class Revenue(MetricView):
    reads = "orders"
    source = "main.sales.orders"
    filter = "status <> 'void'"
    dimensions = {"day": "order_date", "region": {"expr": "region", "comment": "Billing region"}}
    measures = {"revenue": "SUM(amount)", "orders": "COUNT(1)"}


class RevenueByOrder(MetricView):
    source_output = "orders"  # the producer of `orders`, resolved per environment; no `reads` needed
    measures = {"revenue": "SUM(amount)"}
```

## SCD2

History columns `valid_from`, `valid_to` (empty for the current row) and `is_current` are added; rename
them with the `valid_from`, `valid_to` and `current` attributes, and list only the built columns in
`schema`. Changed tracked values close the current row and add a version at the effective time.
Backdated input and conflicting redeliveries fail (`late_input = "drop"` ignores backdated rows).
Corrections of history and removals are not supported.

## Write provenance

Every table write a task makes through the runner records where it came from: the task id, the run id, the plan fingerprint and the code revision (the Git commit of the project root, suffixed `+dirty` with local edits, or `unknown` without a repository; pass `revision=` to `run_plan` to set it). The four facts go into the Delta commit `userMetadata` as one JSON object under a `bricksmith` key, and the latest values into the table properties `bricksmith.last_write.task`, `.run`, `.plan` and `.revision`.

`bricksmith.storage.read_provenance(spark, table)` returns the newest record from the table's history, and [`catalog render --live`](catalog.md#last-writes) shows it per table.

- The commit metadata is a session-wide Delta setting, so writes that carry provenance take turns while they commit; reads and checks still run in parallel.
- Databricks serverless refuses that setting (`CONFIG_NOT_AVAILABLE`). Bricksmith logs it once and keeps the properties commit as the record: the history entry of that commit lists the properties it set, and `read_provenance` reads them from there. On serverless the data commit itself therefore carries no metadata, and a write made outside the runner leaves no record.
- Views, functions and metric views are not stamped.

## Sandbox owner tags and sweep

A project can name one declared target as its developer sandbox. Writes there carry an owner tag, and
`bricksmith sandbox sweep` cleans up what has expired:

```toml
[targets.dev]
schema_prefix = "dev_{user}_"

[sandbox]
target = "dev"        # must be declared under [targets]
ttl_days = 14         # a tag expires this many days after the write that set it (default 14)
untagged_days = 30    # an untagged object is swept once unchanged this long (default 30)
```

- **Tagging.** When a run's context target (`--target`, `BRICKSMITH_TARGET`) is the sandbox target, every table
  and view write the runner makes sets the properties `bricksmith.sandbox.owner` (the `{user}` value,
  `BRICKSMITH_USER`), `bricksmith.sandbox.change` (the `{branch}` value, else the code revision) and
  `bricksmith.sandbox.expires` (an ISO date, today in UTC plus `ttl_days`). The same facts ride beside the write
  provenance under `sandbox` in the commit `userMetadata`. A sandbox run without `BRICKSMITH_USER` is refused before
  it starts; a dry run needs no owner. Runs on other targets are unchanged, and functions are never tagged.
- **Sweeping.** `bricksmith sandbox sweep --project . [--apply] [--today YYYY-MM-DD] [--json]` resolves the sandbox
  target's physical schemas for the project's `<catalog>/<schema>` folders (with this context's `{user}` and
  `{branch}`, so a per-user prefix sweeps only your schemas), lists their tables and views through the workspace
  API (the `sdk` extra) and marks as candidates the objects whose tag expired before today and the untagged ones
  (or with an invalid tag) unchanged for more than `untagged_days`. An untagged object of unknown age is kept, and a
  schema that does not exist is reported as absent.
- **Preview by default.** Without `--apply` nothing changes; with it, exactly the listed candidates are dropped.
- **Never outside the sandbox.** The sweep refuses to start when a sandbox schema is also a physical schema of
  another declared target or of no target; give the sandbox target its own prefix or mappings. Only objects whose
  schema is a sandbox schema are ever decided.

## Inspect, recover, maintain

```python
io = SparkTableIO(spark)
plan = io.explain("c.s.t", frame, operation="merge", options=Totals.declaration.options)  # no effect
print(plan.to_json())
```

A failed write leaves the target at `WriteResult.version_before` unless a post-check failed after the commit;
then `run_plan(spark, plan_restore(target, version=...))` restores it, or re-run the task (writes are
repeat-safe). `plan_retention`, `table_history` and `current_version` cover retention and history. Materialized
views need compute that allows them; otherwise the write raises `UnsupportedError`.

The runner's backend applies registry comments and properties after each write to a table the project registry
declares, keeping unrelated table metadata. A backend you build yourself takes `registry=` and
`registry_tables={physical_or_logical: registry_table}`, or `SparkTableIO.for_context(context, project_root=...)`
to load the project's registry the same way the runner does. Inside a task the session is
`ctx.io.spark`.
