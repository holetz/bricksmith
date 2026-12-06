---
type: how-to
title: "Schema evolution and maintenance"
description: "How to declare a target table, plan its Delta migration and run maintenance."
resource: "src/bricksmith/evolution/**"
timestamp: "2026-11-30T01:00:00-03:00"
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

A task whose declaration cannot be read at HEAD but existed at the base fails as `invalid_declaration`, so a broken
file cannot hide a drop. Tasks are matched by task id, so a table that moves to another physical name is not a drop.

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
