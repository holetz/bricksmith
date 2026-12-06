---
type: standard
title: "Joins and cardinality"
description: "How to state and prove the cardinality of a join so rows are neither lost nor multiplied"
resource: "src/bricksmith/quality/checks_rows.py"
tags: [data-modeling, joins, cardinality]
audience: both
authority: current
maintainer: project
timestamp: "2026-12-06T00:00:00-03:00"
---

# Joins and cardinality

A join is correct when you can say how many rows it returns per input row. State the cardinality before you
write the join and check it.

## Rules

- **Know which side is unique.** `many_to_one` means the other side is unique on the join keys (a fact joined to
  a dimension); `one_to_many` the reverse; `one_to_one` both. `many_to_many` multiplies rows and is almost
  always a modeling mistake.
- **Join on the full key of the unique side.** A partial key silently fans out.
- **Decide what an unmatched row means.** An inner join drops it, a left join keeps it with nulls. Use
  `require_match=True` on the check when a missing match is a defect.
- **Null keys never match.** Count them; do not rely on the join to hide them.
- **Prove it with `Check.cardinality`.** It reports duplicate or null key groups per side and the unmatched
  rows, with bounded samples.
- **Reduce first, then join.** Collapse a many-row side to its grain
  ([collapse to the grain](collapse-to-grain.md)) before joining, instead of deduplicating after a fan-out.

## Worked example

```python
from bricksmith.quality import Check, run_check

orders = [{"customer_id": 1}, {"customer_id": 2}, {"customer_id": 2}]
customers = [{"customer_id": 1}, {"customer_id": 2}, {"customer_id": 2}]  # duplicate dimension row

check = Check.cardinality("customer_id", expect="many_to_one", require_match=True)
result = run_check(check, orders, customers)
assert result.status == "failed"  # the dimension is not unique, so the join would double order 2
```

Fix the dimension (one row per `customer_id`) and the same check passes.
