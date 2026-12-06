---
type: standard
title: "Table types"
description: "Which table base fits which grain and update pattern"
resource: "src/bricksmith/tasks/tables.py"
tags: [data-modeling, tables]
audience: both
authority: current
maintainer: project
timestamp: "2026-12-06T00:00:00-03:00"
---

# Table types

Pick the table base from the grain and from how rows change, not from habit. The bases are described in
[writes](../../how-to/writes.md); this page says when to use each.

| Situation | Base | Why |
|---|---|---|
| Small reference data, rebuilt whole each run | `OverwriteTable` | Same table every run; nothing to reconcile |
| Seed data written once | `StaticTable` | Skipped once populated |
| Facts for a period (a day, a month) that can be recomputed | `SliceTable` | Only the slice changes, so a re-run is idempotent |
| Entities that change in place and keep one current row per key | `MergeTable` | Upsert on `keys` |
| Immutable events where each key arrives once | `AppendTable` | Inserts absent keys only |
| Entities whose history matters | `Scd2Table` | One row per key per validity interval |

## Rules

- **Facts and events are append or slice; entities are merge or SCD2.** Do not merge an immutable event table;
  it hides duplicates instead of surfacing them.
- **Use `SliceTable` when you can recompute a period**, because a repeated or backfilled run replaces the same
  slice instead of duplicating it.
- **`Scd2Table` changes the grain**: the key is the entity key plus the validity interval. Use it only when
  readers need history; otherwise keep one current row with `MergeTable`.
- **`allow_duplicates = True` on `AppendTable` is not idempotent.** Use it only for logs where a repeat run is
  acceptable.

## Worked example

Customers change address and the business asks "where did this customer live in March": use `Scd2Table` with
`keys = ("customer_id",)` and `tracked` columns. If only the current address matters, use `MergeTable` with the
same key and keep the grain "one row per customer".
