---
type: standard
title: "Collapse to the grain"
description: "How to reduce a many-row source to the target grain with a deterministic rule"
resource: "tests/unit/quality/test_collapse_to_grain.py"
tags: [data-modeling, grain, deduplication]
audience: both
authority: current
maintainer: project
timestamp: "2026-12-06T00:00:00-03:00"
---

# Collapse to the grain

When a source has several rows per target key, choose which row represents the key with an explicit rule. A
rule that depends on row order or on an unrelated column gives a different answer on each run.

## Rules

- **Latest row, not `max`.** To keep the current version of an entity, order by the version timestamp
  (descending) and take the first row. `max(amount)` returns the largest value, which is often a stale row.
- **Always add a tie-breaker.** Two rows can share a timestamp; add a second ordering column (a sequence or
  version number) so the result does not depend on read order.
- **Partition by the key.** The window is `PARTITION BY <key columns>`, matching the target grain exactly.
- **Never use `any`, `first` or `last` without an ordering**; their result is not deterministic.
- **Prove the grain afterwards** with `Check.grain` on the result.

## Worked example

```python
latest = (
    source.withColumn(
        "rn",
        F.row_number().over(
            Window.partitionBy("customer_id").orderBy(F.col("updated_at").desc(), F.col("version").desc())
        ),
    )
    .filter("rn = 1")
    .drop("rn")
)
```

The synthetic test [`test_collapse_to_grain.py`](../../../tests/unit/quality/test_collapse_to_grain.py) runs
the same rule on plain rows: customer 1 has amounts 900 (older) and 100 (newer). `max` keeps 900, the stale row;
latest-by-timestamp keeps 100. Customer 2 has two rows at the same timestamp and the version breaks the tie, so
reversing the input does not change the output. The collapsed rows then pass `Check.grain("customer_id")`.
