---
type: tutorial
title: "Repository layout"
description: "Where tasks, configuration, registry, tests and bundle files live in a bricksmith project, and why the folders carry meaning."
resource: "template/**, examples/**"
timestamp: "2026-12-06T12:00:00-03:00"
audience: both
authority: current
---

# 4. Repository layout

A bricksmith project is a folder tree where a few names carry meaning and everything else is yours to
organize. The [project template](../how-to/template.md) renders a minimal one; the examples under `examples/`
show larger ones.

```text
my-project/
├── pyproject.toml          # the project's dependencies: bricksmith (plus extras) and dev tools
├── uv.lock                 # pinned versions (lesson 1)
├── bricksmith.toml         # project settings: name mappings, bundle, jobs
├── databricks.yml          # bundle name, targets and the Python loader (lesson 3); add it when you deploy
├── .env.example            # the BRICKSMITH_* fields to copy into .env (lesson 2); .env is never committed
├── catalogs/
│   └── <catalog>/
│       └── <schema>/
│           └── *.py        # task classes; any subfolders below the schema are free-form
├── registry/
│   └── columns.toml        # the column registry: names, types and descriptions tables share
├── models/                 # optional: model declarations, one TOML per model
└── tests/
    └── unit/               # offline tests: discovery, registry, task logic
```

## The folders that carry meaning

- **`catalogs/<catalog>/<schema>/`** gives every task under it its logical scope. A class in
  `catalogs/demo/ml/features.py` writing `customer_features` has the id `demo.ml.customer_features`. The
  catalog and schema here are *logical* names; `[mappings]` in `bricksmith.toml` turns them into physical ones
  per environment without changing any id.
- **`bricksmith.toml`** is the only project configuration file bricksmith reads. An empty file is valid: the
  examples ship one, so every setting has a default.
- **`registry/columns.toml`** is read when it exists; see the [registry guide](../how-to/registry.md).

Anything else (helpers, notebooks, SQL files, docs) can live wherever it reads best. Discovery follows only the
`catalogs/` tree, set by `[tasks] root`.

## One tree for every kind of task

Data, model and monitoring tasks are classes of the same tree and share one graph and one runner. Whether they
share a schema is your choice, and the examples show both:

```bash
uv run bricksmith tasks list --project examples/shared_schema      # every task in demo.ml
uv run bricksmith tasks list --project examples/dedicated_scope    # demo.ml_data and demo.ml_churn
```

`shared_schema` keeps sources, features, models and monitoring in `catalogs/demo/ml/`; `dedicated_scope`
splits data and model tasks into two schemas. Neither layout is required by the task kinds; see
[decision 0009](../decisions/0009-one-library-shared-task-scopes.md).

## Start your own

```bash
copier copy <path-or-url-to-bricksmith>/template my-project
cd my-project && uv sync && uv run bricksmith tasks list && uv run pytest
```

Next: [From task classes to job tasks](tasks-to-jobs.md)
