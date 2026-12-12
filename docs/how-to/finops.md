---
type: how-to
title: "Project cost table"
description: "How to declare a CostUsageTable that collects the workspace's billed usage at list price with each row attributed to the project's jobs, warehouses or tags, and how to read it and the wasted-runs table."
resource: "src/bricksmith/tasks/cost_usage.py, src/bricksmith/costs/collect.py, src/bricksmith/costs/attribution.py"
timestamp: "2026-12-12T03:30:00-03:00"
audience: both
authority: current
---

# Project cost table

`CostUsageTable` is a built-in merge table that stores the billed usage of the workspace with each row attributed to a
resource the project declares. It reads `system.billing.usage` joined with the list prices through
`bricksmith.billing` (the same join the [portal Costs screen](costs.md) uses), so the money is the **list price**, never
an invoice.

## Declare it

`cost_usage` picks the kind. The kind fixes the schema, the merge keys and the primary key: do not declare them.

```python
from bricksmith.tasks import CostUsageTable


class ProjectCosts(CostUsageTable):
    cost_usage = "usage_daily"
    cost_days = 35
    cost_jobs = {"load_orders": "123456789"}
    cost_warehouses = {"reporting": "abcdef0123456789"}
    cost_tag_keys = ("project", "cost_center")


class WastedRuns(CostUsageTable):
    cost_usage = "wasted"
    cost_days = 35
```

| Attribute | Meaning |
|---|---|
| `cost_usage` | `usage_daily` (daily billed usage, attributed) or `wasted` (failed job runs and their cost) |
| `cost_days` | The window re-read on every run, default 35. Billing lags a run by hours, so late rows are merged, not duplicated |
| `cost_jobs` | `{declared key: job id}` of the project's jobs |
| `cost_warehouses` | `{declared key: SQL warehouse id}` of the project's warehouses |
| `cost_tag_keys` | Usage tag keys that attribute a row the declared resources do not |

Unknown or malformed options are refused when the task is declared.

## Read it

Each `usage_daily` row carries the date, SKU, unit, quantity, `list_cost`, `currency` and an `attribution`:

1. `job:<key>`: the row's job is one of `cost_jobs`.
2. `warehouse:<key>`: the row's warehouse is one of `cost_warehouses`.
3. `tag:<key>=<value>`: the row carries the first declared tag key that has a value.
4. `unattributed`: none of the above. Spend never disappears; it lands here.

A row with no list price keeps its `quantity`, has a null `list_cost` and `priced = false`. `effective_cost` is null:
the cost columns of `system.billing` are not confirmed yet. The `wasted` rows are runs that ended `FAILED`, `ERROR` or
`TIMED_OUT`, with the DBU and list cost they burned.

## Limits

- The task reads `system.billing` and `system.lakeflow`, so the run's identity needs access to them. The Free Edition
  profile used for the proof reported `system.billing.usage` as unreadable, so the live proof is recorded as
  unsupported there; see the [evidence](../project/evidence/cost-usage-free.md).
- Resources come from the ids you declare, not from the bundle.
