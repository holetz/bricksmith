---
type: how-to
title: "Governance"
description: "How to declare, plan and apply tags, grants and metadata for managed resources."
resource: "src/bricksmith/governance/**"
timestamp: "2026-11-28T19:00:00-03:00"
audience: both
authority: current
---

# Governance

`bricksmith governance` declares tags, grants and metadata for **managed** resources, plans the
statements, applies them on request and audits what is actually in place.

## Configure

See `examples/governance/governance.toml` for a complete neutral example. Key ideas:

- `categories` are yours; `unclassified` always exists and is the default.
- Principals are logical names mapped per environment; an unknown, unmapped or expired mapping
  fails before anything runs. Real identities do not belong in the repo.
- Only `managed = true` resources are touched. `{catalog}`/`{schema}` placeholders come from
  `--var` (the context catalog is the default `catalog`).
- `[[policy]]` rules and `--hook module:callable` hooks map a classification to tags and grants.

## Declare on a table task

A [table task](writes.md) declares its own controls; `--project` adds the project's table tasks to the managed
resources of `plan`, `apply` and `audit`, under their physical names:

```python
class Customers(MergeTable):
    keys = ("customer_id",)
    schema = {
        "customer_id": "bigint",
        "email": {"type": "string", "tags": {"sensitivity": "restricted"}},  # a column tag
    }
    owner = "data_owners"  # a logical principal, mapped per environment
    tags = {"domain": "sales"}
    grants = {"analysts": "SELECT", "stewards": ["SELECT", "MODIFY"]}
    masks = {"email": "main.security.mask_email"}  # applied as SET MASK
    row_filter = "main.security.region_filter(region)"  # applied as SET ROW FILTER ... ON (region)
```

- `owner` is stored as the owner tag (like `owner` in `governance.toml`) and must be mapped like any principal.
- `tags` are table tags and the `tags` of a `schema` column are column tags (`column:tag` controls, read from
  `information_schema.column_tags`). `grants` maps a logical principal to one privilege or a list.
- `masks` (column to function) and `row_filter` are applied to the table. A value is a function or
  `function(col, col)`: the columns become `USING COLUMNS (...)` for a mask and `ON (...)` for the filter. The
  function must already exist; a missing one is a platform refusal shown on the control. A live mask or filter
  with a different function is replaced, one nobody declared is reported as external and kept. They apply to
  tables only: on a view, schema or catalog the control stays `unavailable`.
- A table declared both in `governance.toml` and by a task is an error. The table `comment` and `properties` belong
  to creation and [schema evolution](schema-evolution.md), not to governance.

## Run

```bash
bricksmith governance plan  --config governance.toml --var schema=sales
bricksmith governance apply --config governance.toml --var schema=sales --confirm
bricksmith governance audit --config governance.toml --var schema=sales [--json]
bricksmith governance plan  --config governance.toml --project .       # plus the table tasks' controls
```

`plan` and `audit` also accept `--live state.json` to work offline.

## What the states mean

| State | Meaning |
|---|---|
| desired | declared, not present live |
| applied | statement succeeded but the live state does not show it yet |
| verified | read back from the platform and matching |
| unavailable | cannot be applied or read; the reason is shown |

Classification is a tag: **metadata only, never masking**. Declared column masks and row filters are applied
to tables (an applied mask is not verified to be effective). Reconcile never revokes or unsets: extra tags, grants and policies are
reported as external (`governance.external.*`) and left alone.

## Reports

`governance_report(audit)` returns coverage (managed, unmanaged, per-classification, unclassified
list, state totals) and per-resource controls for catalog documentation.
`governance_findings(audit, severity)` returns registry-style findings; set severity per rule or
glob in `[severity]` (`error`, `warning`, `off`).

## Platform support

Proven on the free workspace: table tags, a table grant to a built-in group, comments, reading tags
through `information_schema`, grants through `SHOW GRANTS`, and reading column masks and row filters
(see `docs/project/evidence/bs-15-free.md`). Not proven: schema/catalog/view controls (planned the same way,
no remote proof), table properties apply (offline only), and applying a mask or row filter (offline only).
