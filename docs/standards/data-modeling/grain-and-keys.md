---
type: standard
title: "Grain and keys"
description: "How to choose a table's grain, declare its keys and prove the grain holds"
resource: "src/bricksmith/quality/**"
tags: [data-modeling, grain, keys]
audience: both
authority: current
maintainer: project
timestamp: "2026-12-06T00:00:00-03:00"
---

# Grain and keys

The **grain** of a table is what one row means: "one row per order", "one row per customer per day". Decide
it first, in one sentence, and write it in the table `comment`. Every other choice (keys, table type, joins)
follows from it.

## Rules

- **Name the grain before the columns.** If the sentence needs "or", the table has two grains; split it.
- **The key is the grain.** `keys` (the merge key) and `primary_key` list exactly the columns that make a row
  unique, no more. Adding a column "to be safe" silently changes the grain.
- **Keys are never null.** A null key row cannot be matched, merged or joined.
- **Prefer stable business or surrogate keys** over values that change (names, statuses, free text).
- **Declare, then prove.** `primary_key` and `foreign_keys` are informational in Unity Catalog; the grain is
  proved with the shipped `Check.grain` (unique on the columns, no null key) on the output.
- **A foreign key references the producer's primary key**, and the referenced task is produced first
  (see [writes](../../how-to/writes.md#layout-description-and-constraints)).

## Worked example

```python
class Orders(MergeTable):
    keys = ("order_id",)
    comment = "One row per order"
    schema = {"order_id": {"type": "bigint", "nullable": False}, "customer_id": "bigint", "amount": "decimal(12,2)"}
    primary_key = ("order_id",)
    foreign_keys = {"fk_orders_customer": {"columns": ["customer_id"], "references": "customers"}}
```

The grain proof, on rows or through the check tasks ([quality](../../how-to/quality.md)):

```python
from bricksmith.quality import Check, run_check

assert run_check(Check.grain("order_id"), rows).status == "passed"
```

A source with several rows per key is not at the grain yet; see [collapse to the grain](collapse-to-grain.md).
