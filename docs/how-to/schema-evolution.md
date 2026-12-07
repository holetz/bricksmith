---
type: how-to
title: "Schema evolution and maintenance"
description: "How to declare a target table, plan its Delta migration, rename or move tables, rename columns in bulk and run maintenance."
resource: "src/bricksmith/evolution/**"
timestamp: "2026-12-06T11:30:00-03:00"
audience: both
authority: current
---

# Schema evolution and maintenance

Declare the table you want; bricksmith compares it with the live Delta table, plans the migration, and applies
only what your policy allows. Specification: [BS-05](https://github.com/holetz/bricksmith/blob/quenching/specs/archive/12.md).

## Declare

A table task's attributes are its declaration: `schema` (columns with type, nullability and comment), `comment`,
`primary_key`, `foreign_keys`, `checks`, `properties`, `cluster_by`, `evolution` and `maintenance` (see
[writes](writes.md)); the task's foreign keys reference the physical tables the graph resolves for them. For a
table no task owns, use a TOML or JSON file (or `TableSchema.from_dict`):

```toml
comment = "orders"
primary_key = ["id"]                 # optional; omit to leave keys alone

[[columns]]
name = "id"
type = "int"
nullable = false

[[columns]]
name = "value"
type = "decimal(12,2)"

[[columns]]
name = "customer_id"
type = "bigint"

[checks]
positive = "value > 0"

[properties]
"team.tag" = "kept"

[foreign_keys.fk_orders_customer]    # optional; references a physical table here
columns = ["customer_id"]
references = "main.sales.customers"
ref_columns = ["customer_id"]        # optional; omit to compare columns and table only

[evolution]                          # the policy; everything not listed is refused
renames = { amount = "value" }       # declared, never inferred
narrowing = "refuse"                 # or "checked"
incompatible = "refuse"              # or "checked"
destructive = false                  # true allows dropping columns

[maintenance]
cluster_by = ["id"]
optimize = {}
vacuum = { retain_hours = 168 }
schedule = "0 3 * * 0"
```

Only what you declare is managed: undeclared checks, properties, foreign keys and (unset) comments or keys stay as
they are. A declared foreign key missing on the live table is added; one whose columns or referenced table changed
is dropped and added again. Both are compatible changes.

## Command line

Pass a table task id and omit `--declared` to use the task's attributes (`--project` sets the project root,
default `.`): `bricksmith schema plan main.sales.orders --project .`. With a file:

```bash
bricksmith schema diff  main.sales.orders --declared orders.toml        # --check exits 4 on differences
bricksmith schema plan  main.sales.orders --declared orders.toml --json # no effects; exit 4 when blocked
bricksmith schema apply main.sales.orders --declared orders.toml        # --allow-destructive for drops
bricksmith schema maintain main.sales.orders --declared orders.toml     # plan only; add --run to execute
```

`--live snapshot.json` (a `TableSchema.to_dict` dump) runs `diff` and `plan` with no workspace. `--narrowing`,
`--incompatible` and `--allow-destructive` raise the policy for one run.

## Guard published columns in CI

`bricksmith schema guard --base origin/main --project .` compares the declared columns of every table task at the
base git ref with the working tree and exits 4 when a column disappears or changes type without being declared. It
reads source statically and never opens a workspace, so it runs in any CI job that has the git history (`--json`
for machine output). The base is extracted with `git archive` into a temporary directory that is removed after.

| Change since the base | Result |
|---|---|
| column or struct field removed | fails, unless it is the source of a declared `renames` entry or the task sets `destructive = true` |
| narrowing or incompatible type change | fails, unless `narrowing` / `incompatible` is `checked` |
| widening, added column, comment | passes |
| `renames` entry whose source is missing or whose target already exists in the base | fails (`invalid_rename`) |
| a task removed from the project | listed as informational, never fails |

### Views and their consumers

The guard also compares the view tasks (`View`, `MaterializedView`, `MetricView`). A view that disappears from the project
(a rename is a removal plus a new name) fails as `renamed_view` for every task read that still names it, so a consumer
can no longer keep serving an old object silently. Dashboards are declared in Python, so the guard never imports them:
pass their reads in a JSON file, `bricksmith schema guard --base origin/main --consumers consumers.json`, where each
label maps to the logical names it reads, for example `{"dashboard:sales": ["orders_view"]}`.
`bricksmith.dashboards.reads(dashboard)` returns those names for a declared dashboard. A view removed with no consumer
left is informational; updating the consumer (or restoring the name) clears the failure.

A task whose declaration cannot be read at HEAD but existed at the base fails as `invalid_declaration`, so a broken
file cannot hide a drop. Tasks are matched by task id, so a table that moves to another physical name is not a drop.

## Rename or move tables

Column renames live in the declaration; whole tables move with a relocation map, TOML or JSON:

```toml
allow_copy = false                   # true allows cross-catalog moves (a copy; history is lost)
watch_jobs = ["nightly_load"]        # optional; jobs that block the move while they run

[moves]
"main.sales.orders" = "main.sales.orders_v2"   # rename in place
"main.raw.items" = "main.core.items"           # move to another schema of the same catalog
```

```bash
bricksmith schema relocate moves.toml            # preview: strategy, state, rows, version, running jobs
bricksmith schema relocate moves.toml --apply    # run, verify and journal each move
bricksmith schema codemod moves.toml --root .    # preview the reference rewrite as a diff
bricksmith schema codemod moves.toml --apply     # write it
```

A move inside one catalog is `ALTER TABLE ... RENAME TO`: metadata only, so the Delta history, grants and
properties stay with the table. A move across catalogs cannot be a rename; it is refused unless `allow_copy` is
true, and is then a `DEEP CLONE` followed by dropping the source, which starts a new history (the plan says
`history lost`).

Before each move the source's row count and latest version go into a journal (`<map stem>.journal.json`, or
`--journal`); after it the target must hold the same rows and, for a rename, still list that version in
`DESCRIBE HISTORY`. A failed run leaves the journal at the failed move, and running the same command again resumes:
finished moves show as `done`, a moved but unverified one is verified, a copy that stopped after the clone is
verified and its source dropped. Running it once more is a no-op.

Apply refuses before changing anything (exit 4) when a move is blocked, its target already exists, neither name
exists, or an active job run references a source or target name in its settings or belongs to a job named in
`watch_jobs`. The job check is textual: a job that builds table names at run time is not seen, so name it in
`watch_jobs`. Chained maps (a target that is also a source) are refused; run them as two maps. Only Delta tables
move, not views, functions or volumes.

`schema codemod` rewrites literal three-part references to each source, plain or backtick-quoted and in any case,
in `*.py`, `*.sql`, `*.toml`, `*.json`, `*.yml`, `*.yaml` and `*.md` files (`--include` replaces the list),
skipping `.git`, virtual environments, `node_modules`, `build` and `dist`. Longer names, other schemas and
two-part or unqualified names are left alone. The library forms are `bricksmith.evolution.relocate`
(`plan_live`, `apply_relocation`) and `bricksmith.evolution.codemod` (`plan_codemod`, `apply_codemod`).

## Rename columns across tables

A declared rename (`evolution = {"renames": ...}`) changes one table during a normal write. A bulk rename, done on
its own and not as part of a deploy, uses a rename map:

```toml
rehearsal_schema = "main.scratch"    # where the rehearsal clones go; must not hold a mapped table
watch_jobs = ["nightly_load"]        # optional; jobs that block apply while they run

[tables."main.sales.orders"]
cust_no = "customer_id"              # top-level column
"addr.zip" = "postal_code"           # nested struct field: dotted path = new leaf name

[tables."main.sales.lines"]          # no renames: a consumer whose foreign keys to a renamed key are rewired
```

```bash
bricksmith schema rename-columns renames.toml              # preview: ordered statements per table, gate status
bricksmith schema rename-columns renames.toml --rehearse   # rehearse every table on a shallow clone
bricksmith schema rename-columns renames.toml --apply      # apply, record restore versions, verify
bricksmith schema rename-codemod renames.toml --root .     # preview the code and docs rewrite as a diff
bricksmith schema rename-codemod renames.toml --apply      # write it
```

The plan orders each table's statements: enable column mapping by name when it is off (an irreversible protocol
upgrade), drop the primary key when it holds a renamed column, drop checks that mention a renamed path, rename
nested fields deepest first and then top-level columns, then re-add the checks with the new names and the primary
key. Foreign keys of any mapped table whose columns or referenced columns are renamed are dropped before every
table and re-added, renamed, after them all; list a table that references a renamed key with no renames so its
foreign key is rewired too. A missing table, a missing source column, a target that already exists or a primary key
without a known constraint name refuses the table. Renames already done are skipped, so a finished map plans
nothing.

`--rehearse` creates a shallow clone of each table in `rehearsal_schema`, plans and runs the same renames on the
clone, checks that the new paths exist, the old ones are gone and the row count is unchanged, and drops the clone
whether it passed or not. The result goes into the journal (`<map stem>.journal.json`, or `--journal`) with the
table's live fingerprint. Foreign-key statements are listed as not rehearsed: a clone cannot prove a constraint
that points at another table.

`--apply` refuses before any change (exit 4) unless every table with renames has a passing rehearsal made against
its current schema, no table is refused, and no active job run references a mapped table or belongs to a job in
`watch_jobs` (the same check as `relocate`). It then records, per touched table, the row count and the latest Delta
version with its restore statement (`RESTORE TABLE ... TO VERSION AS OF n`), stores the statement program, and runs
it one statement at a time, verifying each table after its last statement. A failure leaves the journal at the
failed statement and running the same command resumes there, re-verifying a table whose verification failed. The
restore statement is printed, never run: restoring does not undo the column-mapping upgrade and discards writes made
after that version.

`schema rename-codemod` rewrites a renamed column only in files that name a mapped table (its last name part as a
whole identifier, so `orders`, `s.orders`, `main.sales.orders` and backtick forms all count). In those files every
renamed top-level column is rewritten as a whole identifier, qualified or not (`cust_no`, `o.cust_no`), and every
nested field by its dotted path, case-sensitively; this covers tasks, SQL, docs and the registry file, which names
its tables. A file naming two tables that rename one column it uses to different names is reported as ambiguous and
left as it is. The map and its journal are never rewritten. Names built at run time, files that use a column without
naming its table and views over a renamed table are not changed; review the preview before `--apply`. The library
forms are `bricksmith.evolution.column_rename` (`plan_live`, `rehearse`, `apply_column_renames`) and
`bricksmith.evolution.column_codemod` (`plan_column_codemod`).

## What is allowed

| Change | Class | Needs |
|---|---|---|
| add nullable column or struct field, rename, widen a type, allow nulls, comments, checks, foreign keys, properties | compatible | declared (rename: `renames`) |
| narrowing, incompatible family, tighten nullability, add NOT NULL column | incompatible | `narrowing` / `incompatible` = `checked` |
| drop a column | destructive | `destructive = true` |

Widening is exact only: `int` to `bigint`, `float` to `double`, `decimal(10,2)` to `decimal(12,2)` or
`(12,4)`; `decimal(10,2)` to `(10,4)` is narrowing because integer digits shrink. `checked` converts only after
verifying every value survives a cast and back, then rewrites through a temporary column (the column moves to the
end); nested type rewrites are blocked. Rename and drop turn on Delta column mapping, and widening turns on type
widening; both are protocol upgrades that cannot be undone, and the plan lists them first.

A check that references a changing column is dropped before the change and re-created after it, with the
declared expression or the live one with renames applied. Re-running a migration is a no-op.

## In a write

```python
class Events(AppendTable):
    keys = ("id",)
    schema = {"id": "bigint", "value": "decimal(12,2)", "source": "string"}
    comment = "Raw events"
    cluster_by = "auto"
    evolution = {}  # compatible changes only

    def build(self, ctx): ...
```

The task's declaration is the target: a missing table is created from it in one write plan (see
[writes](writes.md#layout-description-and-constraints)), and on later runs added columns, widened types, comments,
checks, properties and a changed `cluster_by` are migrated before the write, while narrowing and drops are refused
with nothing written. For a write without a declared schema the input's columns are the declaration. Without
`evolution` a differing schema is rejected. Clustering is managed only while the table declares `cluster_by`:
removing it leaves the live clustering as it is.

## Maintenance

Writes never optimize, vacuum or recluster existing data. The `maintenance` attribute (or section) is read only
by `plan_maintenance` / `schema maintain`, so cost and schedule are decided apart from task writes; run it from its
own job on the declared `schedule`.
