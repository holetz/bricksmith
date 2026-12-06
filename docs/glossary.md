---
type: glossary
title: "Glossary"
description: "bricksmith terms in this repository's sense, each linked to the how-to that explains it."
resource: "docs/how-to/**"
timestamp: "2026-12-06T03:30:00-03:00"
---

# Glossary

One sentence per term; the linked page holds the detail.

## Terms

* [ABT](how-to/model-development.md) — the analytical base table: one row per entity and closing, built from the spine plus lookups, used to train or score a model.
* [Availability lag](how-to/feature-store.md) — the whole periods between the closing a feature row describes and the closing at which it becomes known and is stored.
* [Closing](how-to/feature-store.md) — the last day of a period (month, quarter, week, day, …) at which a row's values are read "as known then".
* [Exclusion cascade](how-to/model-development.md) — the ordered rules that flag every population row with an exclusion reason; excluded rows stay in the population and only the training ABT drops them.
* [Exemption](how-to/tasks-and-graph.md) — a dated waiver of one graph validation rule for one subject, which fails validation once it expires.
* [Grain](how-to/registry.md) — the columns that identify one row of a table, declared once and checked by quality checks.
* [Grant](how-to/running.md) — an explicit `OBJECT:OPERATION` authorization that a protected target needs before a run may write it.
* [Input guard](how-to/operations.md#input-guard) — the check just before a task runs that its declared inputs exist and hold rows, else the task ends blocked.
* [Lag](how-to/writes.md#processing-periods) — how many periods back a period task goes from today when no `--period` is given.
* [Mapping](how-to/tasks-and-graph.md) — a `bricksmith.toml` entry turning a logical catalog or schema name into a physical one without changing task ids.
* [Named sample](how-to/model-development.md) — a window of closings with a role (development, out-of-time, …) that selects which rows a stage uses.
* [Period](how-to/writes.md#processing-periods) — the unit a period task processes, resolved to a period end from `--period` or today and its lag.
* [Plan](how-to/running.md) — the readable, fingerprinted list of what a run would do per task, produced before anything executes.
* [Plan fingerprint](how-to/running.md) — the hash of a plan's graph, physical names and targets; a grant or apply against a changed one fails as `stale_plan`.
* [Profile](how-to/context-and-cli.md) — a named Databricks credential set selected explicitly for one run; `DEFAULT` is never substituted.
* [Protected target](how-to/running.md) — an output of a task declared `protected = True`, writable only with a grant.
* [Readiness](how-to/operations.md) — the offline-declared checks on input tables (age, rows, columns, nulls) that say whether a run may start.
* [Replay](how-to/running.md) — re-running only the failed, blocked and not-run tasks of a previous report, with new grants.
* [Scope](how-to/tasks-and-graph.md) — the `catalog.schema` pair a task lives in, given by its folders; short references never cross it.
* [Spine](how-to/feature-store.md) — the population of keys and closings that features are joined to by exact closing equality, shared by training and scoring.
* [Stage](how-to/model-development.md) — one step of the model development flow (population, labels, ABT, scoring) declared on the shared spine.
* [Static task](how-to/tasks-and-graph.md) — a task whose output is computed once and skipped afterwards unless forced.
* [Target](how-to/running.md) — a physical object a task writes, with its declared operations, shown in the plan.
* [Task](how-to/tasks-and-graph.md) — a Python class deriving from a bricksmith base whose literal attributes declare its reads, outputs and operations.
* [Task id](how-to/tasks-and-graph.md) — the `catalog.schema.name` identity of a task output, plus `[key=value]` for a variant, unchanged by mappings.
* [Variant](how-to/tasks-and-graph.md#variants) — one expansion of a task over a parameter mapping, owning its own output.
* [Write strategy](how-to/writes.md) — the table base (overwrite, slice, merge, append, SCD2, static) that fixes what a repeat run does to a table.
