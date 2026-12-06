---
type: how-to
title: "Genie spaces as code"
description: "How to declare a Genie space in Python, resolve its tables to physical names, render it as a deterministic bundle resource and read the limits it is checked against."
resource: "src/bricksmith/dab/genie.py"
timestamp: "2026-12-06T10:30:00-03:00"
audience: both
authority: current
---

# Genie spaces as code

A Genie space is declared in Python and deployed as the `genie_spaces` bundle resource, next to the jobs of
[Bundles and jobs](bundles-and-jobs.md). The portal's Genie screen only reads spaces; this page is how a project
owns one. Nothing is generated to YAML, and rendering the same declaration twice gives byte-identical output, so a
redeploy changes nothing unless the declaration changed.

## Declare a space

List the files that define spaces in `bricksmith.toml`. Every module-level `GenieSpaceSpec` in them is one space:

```toml
[bundle]
genie_spaces = ["genie/sales.py"]   # project-relative .py files; importing one runs its code
```

```python
# genie/sales.py
from bricksmith.dab.genie import Benchmark, ColumnConfig, ExampleSql, GenieSpaceSpec, JoinSpec, TableSource

SALES = GenieSpaceSpec(
    key="sales",  # the bundle resource key
    title="Sales questions",
    warehouse_id="${var.warehouse_id}",  # a literal id or a bundle variable
    sources=(
        TableSource(
            task="main.sales.orders",  # a graph task id, resolved to its physical table
            columns=(ColumnConfig("status", "Order state", synonyms=("state", "stage")),),
        ),
        TableSource(task="main.sales.customers", description="One row per customer"),
        TableSource(identifier="ref.shared.calendar"),  # a table no task writes
    ),
    instructions=("Answer in the project currency.",),
    examples=(ExampleSql("How many orders?", "SELECT COUNT(*) FROM orders"),),
    joins=(JoinSpec("main.sales.orders", "main.sales.customers", "`orders`.`cid` = `customers`.`cid`"),),
    functions=("ref.shared.fiscal_quarter",),
    sample_questions=("What sold last week?",),
    benchmarks=(Benchmark("Order count", "SELECT COUNT(*) FROM main.sales.orders"),),
)
```

A task source resolves through the same project mappings as every other resource, so `main` becomes the physical
catalog of the context. A task that writes several tables needs `output="<name>"` to choose one. Joins name sources by
the same `task` id or `identifier` they were declared with; the relationship is one of `ONE_TO_ONE`, `ONE_TO_MANY`,
`MANY_TO_ONE` (default) and `MANY_TO_MANY`. `targets=("prod",)` limits the space to those deploy targets, `parent_path`
chooses the workspace folder and `description` the text shown beside the title.

Check and read the result offline, without Spark or a workspace:

```bash
bricksmith bundle validate --project .          # counts genie_spaces and lists every finding
bricksmith bundle resources --project . --json  # the serialized_space of each space
```

## What is rendered

The body follows the Genie `serialized_space` schema version 2. Ids are 32 lowercase hex characters derived from the
space key, the item kind and its content, so they never change between renders and never collide. Arrays are sorted
(items by id, tables by identifier, columns by name, synonyms alphabetically), keys are sorted and text is stored as
arrays of lines. `instructions` become the space's single text instruction.

## Limits that fail the build

A declaration that the API would reject is an error of `bundle validate` and of `load_resources`, so nothing is
deployed. Nothing is truncated silently.

| Check | Code |
|---|---|
| A line over 25,000 characters, a description over 16,384 bytes, a repeated field over 10,000 items, more than 500 benchmarks | `genie_limit` |
| No table source, an unknown task, a task with several outputs and no `output`, a malformed table or function identifier | `genie_source` |
| Two identical items (same id), a table or column declared twice | `genie_duplicate` |
| A join side that is not a declared source, an unknown relationship | `genie_join` |
| An empty title, warehouse or text, a malformed key | `genie_empty`, `genie_key` |
| A declaration file outside the project, missing, failing to import or defining no space | `genie_load` |

## Deploy

Deploying is the ordinary bundle flow: `bricksmith.dab:load_resources` adds each space with the `databricks-bundles`
`add_genie_space` call, so it needs the `bundle` extra and a Databricks CLI that supports the `genie_spaces` resource.
Preview with `bundle plan` and apply with `bundle apply` as described in [Bundles and jobs](bundles-and-jobs.md).

## Check before deploying

`bundle genie-preflight` checks what the declared spaces need in the workspace before anything is deployed. It
renders the spaces for the selected target, so task sources are checked under their physical names:

```bash
bricksmith --profile <profile> --target dev bundle genie-preflight --project .               # preview
bricksmith --profile <profile> --target dev bundle genie-preflight --project . --inventory   # plus deployed spaces
bricksmith --profile <profile> --target dev bundle genie-preflight --project . --apply       # create folders, deploy
```

`--project` is the root that holds both `bricksmith.toml` and `databricks.yml`. The command runs in this order:

1. Every table and SQL function a space names must exist in Unity Catalog. A missing one is listed under its space
   and the command exits 4 before planning anything.
2. Each `parent_path` folder is looked up. A missing folder is reported as "would create"; an empty `parent_path` uses
   the workspace default, and a path holding a bundle variable (`${...}`) is reported unchecked and never created.
3. The read-only `databricks bundle plan` runs and its changes are shown. A plan that deletes or recreates a resource
   exits 4 unless `--allow-destroy` is given.
4. Without `--apply` the command stops there: nothing is created and nothing is deployed. With `--apply` it creates the
   missing folders and deploys exactly the plan it showed.

`--inventory` lists the spaces the caller can see in the workspace and matches them to the declarations by title:
matched, declared but not deployed, deployed but not declared, and ambiguous when two remote spaces share a declared
title. The inventory only reports; it never deletes or renames a space. `--json` prints the same as one object with
`spaces`, `plan`, `inventory`, `created_folders` and `applied`.

The checks need the `sdk` extra and a profile allowed to read the catalogs and the workspace folders.

## Test a deployed space

`bricksmith bundle genie-test` is a quality gate for one declared space that is already deployed. It needs an explicit
profile, because it asks the space questions as you:

```bash
bricksmith --profile <profile> bundle genie-test --project . --space sales               # sample questions
bricksmith --profile <profile> bundle genie-test --project . --space sales --benchmark   # plus a benchmark run
```

The space is found by `--space-id`, or else as the one deployed space whose title equals the declared `title`; no match
or several matches is a usage error that lists the candidates.

- **Sample questions.** Each declared `sample_questions` entry is asked in a new conversation through the Genie
  Conversation API. A question passes only when the answer executed a SQL statement and that statement `SUCCEEDED`; an
  answer with text only, a failed message or a failed statement fails.
- **Caller identity.** Each executed statement is looked up in query history and must have run as the identity that
  asked (the profile's current user). Query history can lag, so the lookup is retried a few times; a statement that
  never appears fails as `identity-unverified`, distinct from a statement that ran as someone else.
- **Benchmarks.** `--benchmark` starts a benchmark evaluation of the space's benchmark questions, waits for it (at most
  `--timeout` seconds, default 1200) and stores the result as `<UTC time>-<run id>.json` under `--history` (default
  `.bricksmith/genie/<space>/`; commit it if the team should share the baseline). The platform's assessment of each
  question is the verdict: `GOOD` is pass, `BAD` is fail, `NEEDS_REVIEW` is review. The run is compared question by
  question, by question text, with the latest stored run that finished: a question that went from pass to fail is a
  regression. Other changes, new questions and removed questions are listed without failing. A run that does not
  finish `DONE` fails and is stored but never used as a baseline.

Any failure exits 4; `--json` prints every sample's verdict, the benchmark counts and each change. The checks call the
Databricks SDK, so they need the `sdk` extra.
