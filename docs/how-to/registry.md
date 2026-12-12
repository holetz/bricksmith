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
- `matches('regex')` requires the whole value to match the regular expression (Spark `RLIKE`, rendered anchored as `^(?:regex)\z`, so a partial match fails and so does a value with a trailing newline).

A null passes every check; `not_null = true` is what rejects nulls. When a task writes a table the registry
declares (matched by the task's logical output name), each check and `not_null` on a written column becomes a
pre-write check in the write plan and the write fails before anything changes; see
[writing tables](writes.md#key-and-constraint-enforcement). No constraint is added to a live table.

## Registry on task writes

`run apply`, `model train --apply` and `experiment run --apply` load the registry from `registry/columns.toml`
when it exists, apply its checks before each write and its comments and properties after it. `bricksmith.toml`
can move or turn this off:

```toml
[registry]
file = "metadata/columns.toml"   # a declared file must exist
writes = false                   # opt the project's writes out of the registry
```

A project without the file, or with `writes = false`, writes as before. `enforce_registry_constraints = False` on a
task opts one table out of the checks only.

## Check the task graph

`bricksmith registry check --project .` also loads the project's task graph offline (task files are parsed, never
imported or run) and checks the declared outputs and columns of its `Table` tasks against the registry and the
naming preset. Without `--project` the command checks the registry files alone, as before. The project root must hold
`bricksmith.toml`. Findings share ids (`<rule>:<subject>`), severities, the baseline and exceptions with the rest:

| Rule | Fires when | Default |
| --- | --- | --- |
| `naming.*` | an output's catalog, schema or table name, or a declared column name, breaks the preset | error |
| `naming.redundant_word` | a table name repeats a word of its catalog or schema (`main.sales.sales_orders`) | error |
| `registry.type_mismatch` | a declared column type differs from the registry's (`decimal` matches `decimal(18,2)`) and no unexpired override declares it; the message names the class | error |
| `registry.column_unregistered` | a declared column is not defined in the registry | warning |
| `registry.type_conflict` | one column name has different declared types in different tables | error |
| `registry.reference_unknown` | a schema entry references a registry column that does not exist | error |
| `override.unused` | a declared override that no task uses, or that equals the registry type: remove it | warning |
| `graph.invalid` | the graph itself has an error, so a broken project never passes silently | error |

A table is matched to a `[tables."..."]` entry by its logical name, then its physical name; its overrides apply.
Names are logical: a deploy target's prefixes are not considered.

## Declare column overrides

A task that declares a column type different from the registry's is a code-level override. Declare it in the registry
file, with the reason, the author and an expiry, instead of leaving a comment in the code:

```toml
[[overrides]]
table = "main.sales.orders"
column = "amount"
type = "double"
reason = "The upstream feed delivers doubles."
author = "data-team"
expires = "2027-03-31"
```

Every field is required and `expires` is an ISO date, valid through that day. `table` must be a registry table and
`column` a column it defines. Only `type` can be overridden. With `--project`, a task whose declared type equals
an unexpired declaration passes. Every other difference stays `registry.type_mismatch` and its message carries a class:

| Class | Meaning |
| --- | --- |
| `promote` | the same override appears in two or more tables: change the registry type instead |
| `human decision` | a single undeclared difference: declare it with a reason, or fix the task |
| `remove` | a declaration that no task uses, or that now equals the registry type (`override.unused`, warning) |

`override.expired` (error) fires for every declaration past its date, whether or not code uses it, and
`override.table_unknown` and `override.column_unknown` (errors) for declarations that name nothing the registry
defines. `--today` makes expiry deterministic in CI. Comments in existing projects are not migrated automatically.

## Stamp descriptions with provenance

A description can say who read it and what it was checked against. Two optional fields work on a base column, a
table and a table's column override:

```toml
[[columns]]
name = "customer_id"
type = "string"
description = "Stable customer key."
reviewed = "2026-12-01"                                    # a person read the wording that day
verified_against = "3f2a9c1:src/shop/customers.py:10-42"   # commit, path and optional lines it was checked against
```

`verified_against` is `<commit>:<path>` or `<commit>:<path>:<start>-<end>` (1-based, inclusive; the commit is
`git rev-parse HEAD` when you checked). `registry check --repo <root>` (default `.`) compares the cited code at that
commit with the working tree: a change fails `provenance.stale` (error), so the stamp falls with the code and the
description must be checked again. A commit or path git cannot show is the warning `provenance.unverifiable`.
Malformed stamps fail when the registry loads.

```bash
bricksmith registry provenance          # coverage: verified, stale, unverifiable, reviewed, unstamped
bricksmith registry provenance --json
```

The coverage report is read-only and lists every described entry with its state and the share that is verified.
Writing the descriptions is up to you; nothing here generates them.

## Schema columns that reference the registry

A `Table` task's `schema` entry can inherit its type and description from the registry instead of repeating them:

```python
class Orders(OverwriteTable):
    schema = {
        "order_id": {"registry": True},  # the registry column with the same name
        "net": {"registry": "amount", "comment": "Net."},  # another registry column; own comment wins
        "note": "string",
    }
```

An explicit `type` or `comment` in the entry wins. `registry check --project` reports a reference to an unknown
column. A write resolves the references with the registry the Spark backend holds (the table it maps to); a write
whose backend has no registry, or whose registry lacks the column, fails before anything changes. The built frame
of a referencing column is checked for presence, not type, until the task context carries the registry. A
declaration used for schema evolution needs the registry too, so `bricksmith schema` commands refuse a
column that has no type of its own.

## Suggest an existing name before writing code

`bricksmith registry suggest --name <proposed> [--description <text>]` searches the registry's columns and tables for
an existing equivalent, so a name is reused instead of duplicated. It is local and offline: names and descriptions are
split into words, lightly stemmed and matched through a small built-in synonym table (`client` is `customer`, `value`
is `amount`), then scored from 0 to 1 (an exact name is 1.0). The result lists candidates with their score and the
words they share, and a decision: `reuse` when the best score is at least `--min-score` (default 0.5), otherwise `new`.

```bash
bricksmith registry suggest --name client_key --description "identifier for the client"
# client_key: decision reuse (best: customer_id)
#   1.000  column customer_id  [shares customer, id]  - Stable customer key.
```

`--limit` caps the list (default 5), `--json` prints the stable payload `{decision, best, candidates, name}`. The
command always exits 0: it is advice, and `registry check` stays the gate.

## Report exemption debt

Three things exempt a finding: a preset `[[exceptions]]` entry, a registry `[[overrides]]` entry and a baselined
finding. `bricksmith registry debt` counts them per rule (the part of a finding id before the first `:`; overrides
count under the rule `override`) and shows how old they are and when they expire. It is offline and read-only.

```text
rule                               count ceiling  oldest expires    expired
naming.case                            3       3     40d 2027-01-01 1
override                               1       1     70d 2027-02-01 0
```

Age comes from an optional `since = "YYYY-MM-DD"` on an exception or an override; without it the age is `unknown`,
and baseline entries never carry one. `--json` adds every entry (`kind`, `subject`, `reason`, `since`, `expires`,
`age_days`, `days_left`, `expired`) with sorted keys, so identical inputs print identical output. `--today` fixes the
date.

### Ceilings that only decrease

`registry debt --write-ceilings` records the current count of every rule in `registry/ceilings.json`. After that:

- Debt above a rule's ceiling fails (exit 4); a rule with no ceiling has ceiling 0, so new debt never slips in.
- `--write-ceilings` only lowers: each rule keeps the smaller of its ceiling and its debt, a rule that reached zero is
  dropped, and a rule whose debt is above its ceiling makes the command fail without writing.
- `--against <git-ref>` (for example `origin/main` in CI) fails when any ceiling in the file is above the one at that
  ref, so editing the file cannot raise a ceiling. A ref without the file counts as first adoption; an unknown ref is an
  error.
- Deleting the file raises every ceiling: with `--against` and a ref that holds ceilings, a missing working file
  reports every rule at the ref as raised and checks the debt against the ref's ceilings, so the command fails. A
  ref whose file holds no rules still counts as holding the file: its ceilings are 0 and deleting it does not lift them. To
  retire the ratchet, commit the deletion so the ref no longer holds the file.

Without a ceilings file, and without an `--against` ref that holds one, the command only reports and exits 0.

## Ratchet

`bricksmith registry check --write-baseline` records current errors in `registry/baseline.json`.
Later runs tolerate those and fail on new errors. Use `--json` for stable sorted output in CI.

## Metadata for table writes and docs

`table_metadata(registry, "main.sales.orders", existing_comments, existing_properties)` returns
the table comment, column comments and `bricksmith.*` properties merged over what already
exists. `sensitivity_coverage(registry)` lists classified, unclassified and unknown columns.
