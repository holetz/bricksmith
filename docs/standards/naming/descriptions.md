---
type: standard
title: Descriptions
description: How to write table and column descriptions that people and text-to-SQL tools can use
resource: src/bricksmith/registry/**
tags: [naming, registry, descriptions]
generated: { by: quenching/6.13.0, at: 2026-12-06T00:00:00Z }
audience: both
authority: current
maintainer: project
---

# Descriptions

Descriptions are read by analysts and by AI assistants that turn questions into SQL. Both read one
description at a time, without the rest of the project.

## Rules

1. **Describe the data, not the pipeline.** Say what the value means, not which job fills it.
2. **Be self-contained.** Spell out abbreviations and name the unit or currency; never rely on a
   neighbouring column or a page elsewhere.
3. **State key uniqueness.** For a key, say whether it is unique in this table or repeats; a table
   description names its grain (the columns that make a row unique).
4. **Name the referenced table.** For a foreign key, say which table and column it points to.
5. **One or two sentences.** Put allowed values in `checks`, not in prose.

## Good and bad

| Bad | Good |
| --- | --- |
| `order id` | `Order key, unique in this table. Referenced by main.sales.fact_order_items.key_order.` |
| `total` | `Order total in USD, including tax, after discounts.` |
| `Filled by the nightly job` | `Timestamp (UTC) when the order was placed.` |
| `Orders table` | `One row per order. Grain: key_order.` |

An empty description is reported as `registry.description_missing` (a warning by default).
