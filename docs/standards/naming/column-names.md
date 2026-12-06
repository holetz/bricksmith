---
type: standard
title: Column names
description: Role and type prefixes for column names, and the order of the name's parts
resource: src/bricksmith/registry/presets/prefixed.toml
tags: [naming, registry, columns]
generated: { by: quenching/6.13.0, at: 2026-12-06T00:00:00Z }
audience: both
authority: current
maintainer: project
---

# Column names

A column name says what role the value plays and what type of value it is before it says what it is about.

## Shape

`<prefix>_<subject>[_<qualifier>]`, lower snake case. The prefix comes first so that a sorted column list
groups keys, dates and amounts together.

| Prefix | Role or type | Example |
| --- | --- | --- |
| `key_` | identifier or join key | `key_order` |
| `date_` | calendar date | `date_placed` |
| `ts_` | timestamp | `ts_shipped` |
| `is_` | boolean flag | `is_paid` |
| `qty_` | quantity of items | `qty_items` |
| `amt_` | monetary amount | `amt_total` |
| `pct_` | percentage or ratio | `pct_discount` |
| `cnt_` | count of events or rows | `cnt_retries` |
| `name_` | human-readable name | `name_customer` |
| `code_` | short coded value | `code_country` |
| `desc_` | free-text description | `desc_note` |

## Part order

1. Prefix (role/type).
2. Subject (the thing described).
3. Qualifier (a state, unit or period), only when the subject alone is ambiguous: `amt_total_net`.

## Good and bad

| Bad | Why | Good |
| --- | --- | --- |
| `order_id` | no role prefix | `key_order` |
| `total` | no type, no subject | `amt_total` |
| `paid` | boolean not marked | `is_paid` |
| `net_amt_total` | qualifier before prefix | `amt_total_net` |

Enable the check with `--preset builtin:prefixed`; findings are `naming.prefix:column:<name>`.
