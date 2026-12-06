---
type: how-to
title: "Registry and naming checks"
description: "How to validate a column registry and naming rules offline."
resource: "src/bricksmith/registry/**"
timestamp: "2026-10-13T22:33:59-03:00"
audience: both
authority: current
---

# Registry and naming checks

`bricksmith registry check` validates a column registry and naming rules offline (no Spark).

## Files

`registry/columns.toml`:

```toml
version = 1

[[columns]]
name = "customer_id"
type = "string"
description = "Stable customer key."
not_null = true
sensitivity = "internal"

[tables."main.sales.orders"]
description = "One row per order."
grain = ["order_id"]

[tables."main.sales.orders".columns.order_id]
type = "bigint"
description = "Order key."

[tables."main.sales.orders".columns.customer_id]
sensitivity = "confidential"   # override of the base column
```

`registry/naming.toml` (optional; every key is optional):

```toml
version = 1
vocabulary = ["order", "customer", "id"]

[scopes.column]
case = "snake"
vocabulary = true        # tokens must come from the vocabulary
suffixes = ["_id", "_at"]

[severity]
"naming.*" = "error"
"registry.description_missing" = "warning"

[[exceptions]]
finding = "naming.suffix:column:status"
reason = "Legacy column kept until the next migration."
expires = "2027-03-31"
```

## Opt-in naming preset

The neutral defaults enforce only case. For role and type prefixes on columns and a table-type prefix on
tables, load the shipped preset by name:

```bash
bricksmith registry check --preset builtin:prefixed
```

It is data (`src/bricksmith/registry/presets/prefixed.toml`); copy it to `registry/naming.toml` to adapt it.
The conventions behind it are in [naming standards](../standards/naming/index.md).

## Column checks

A column's `checks` list is a closed grammar, validated when the registry loads (a malformed entry fails
`bricksmith registry check`):

```toml
[[columns]]
name = "country"
type = "string"
checks = ["in('BR', 'AR', 'CL')", "matches('^[A-Z]{2}$')"]

[[columns]]
name = "score"
type = "int"
not_null = true
checks = ["between(0, 100)"]
```

- `in(...)` lists allowed values (quoted strings, `''` for a quote, or numbers).
- `between(lo, hi)` is an inclusive range of numbers or quoted strings such as ISO dates.
- `matches('regex')` requires the value to match the regular expression (Spark `RLIKE`).

A null passes every check; `not_null = true` is what rejects nulls. When a task writes a table the registry
declares (matched by the task's logical output name), each check and `not_null` on a written column becomes a
pre-write check in the write plan and the write fails before anything changes; see
[writing tables](writes.md#key-and-constraint-enforcement). No constraint is added to a live table.

## Registry on task writes

`run apply` and `model train --apply` load the registry from `registry/columns.toml` when it exists, apply its
checks before each write and its comments and properties after it. `bricksmith.toml` can move or turn this off:

```toml
[registry]
file = "metadata/columns.toml"   # a declared file must exist
writes = false                   # opt the project's writes out of the registry
```

A project without the file, or with `writes = false`, writes as before. `enforce_registry_constraints = False` on a
task opts one table out of the checks only.

## Ratchet

`bricksmith registry check --write-baseline` records current errors in `registry/baseline.json`.
Later runs tolerate those and fail on new errors. Use `--json` for stable sorted output in CI.

## Metadata for table writes and docs

`table_metadata(registry, "main.sales.orders", existing_comments, existing_properties)` returns
the table comment, column comments and `bricksmith.*` properties merged over what already
exists. `sensitivity_coverage(registry)` lists classified, unclassified and unknown columns.
