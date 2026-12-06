---
type: standard
title: Table names
description: Table-type prefixes and version suffixes for table names
resource: src/bricksmith/registry/presets/prefixed.toml
tags: [naming, registry, tables]
generated: { by: quenching/6.13.0, at: 2026-12-06T00:00:00Z }
audience: both
authority: current
maintainer: project
---

# Table names

A table name starts with its type, so a reader knows how to join it before opening it.

| Prefix | Table type | Example |
| --- | --- | --- |
| `dim_` | descriptive entity, one row per entity | `dim_customer` |
| `fact_` | events or measurements, one row per event | `fact_orders` |
| `bridge_` | many-to-many link between two entities | `bridge_order_product` |
| `stg_` | staging copy of a source, not for consumers | `stg_orders_raw` |
| `agg_` | pre-aggregated rollup | `agg_orders_daily` |
| `ref_` | small reference or lookup list | `ref_country` |

Catalog and schema names stay plain lower snake case; the prefix applies to the table part of
`catalog.schema.table`.

## Version suffix

When a table changes meaning (not just gains a column), publish the new shape beside the old one with
a `_v<number>` suffix: `fact_orders_v2`. Keep the unversioned name for the version consumers should
use today, and retire the older version only after its consumers move. The suffix is documented
convention; the preset does not check it.

## Good and bad

| Bad | Why | Good |
| --- | --- | --- |
| `orders` | no table type | `fact_orders` |
| `customer_dim` | prefix must come first | `dim_customer` |
| `fact_orders_new` | "new" ages badly | `fact_orders_v2` |
