---
type: standard
title: "Code conventions"
description: "How project code is laid out, named, typed and kept importable in a bricksmith project"
resource: "**/*.py"
tags: [code, conventions, python]
audience: both
authority: current
maintainer: project
timestamp: "2026-12-06T00:00:00-03:00"
---

# Code conventions

These conventions keep a project's tasks discoverable, reviewable and cheap to import. They apply to the
code a team writes on top of bricksmith, and to bricksmith itself.

## Rules

- **One task, one class, one file.** A task lives under `catalogs/<catalog>/<schema>/` and declares its inputs
  and outputs as class attributes ([tasks and the graph](../../how-to/tasks-and-graph.md)). Attribute values
  are literals, because discovery parses the file without importing it.
- **Prefer a table base over a hand-written write.** `MergeTable`, `SliceTable` and the other
  [table bases](../../how-to/writes.md) own the schema check and the write; a task's own code builds a
  DataFrame and returns it.
- **Keep imports light.** Import heavy libraries (Spark, MLflow, clients) inside the function that uses them,
  not at module top, when the module is also imported for discovery or a CLI command.
- **No hard-coded environment.** Catalog, schema, workspace and secret names come from the project
  configuration and the selected context, never from string literals in task code.
- **Names say what the value holds.** Columns and tables follow the [naming standards](../naming/index.md);
  Python names are `snake_case` for functions and variables, `PascalCase` for classes.
- **Type the public surface.** Functions other modules call carry type hints; the type checker runs in the gate.
- **Fail with a message that names the fix.** Raise a specific exception with what was expected, what was
  found and where; never swallow an exception to keep a job green.
- **Format and lint with the project's tools.** `ruff format` and `ruff check` decide style; do not argue it in
  review.
- **English for code, comments and docs.** Comments explain why, never restate what the next line does.

## Before and after

```python
# before
def run(self, ctx):
    import pandas as pd

    df = ctx.spark.table("prod_catalog.sales.orders").toPandas()  # hard-coded catalog, driver collect
    try:
        return ctx.spark.createDataFrame(df[df.amount > 0])
    except Exception:
        return None
```

```python
# after
def build(self, ctx):
    return ctx.read("orders").where("amount > 0")
```
