---
type: tutorial
title: "From task classes to job tasks"
description: "How a task class becomes a node of the graph and then a job task with its dependencies."
resource: "src/bricksmith/tasks/**, src/bricksmith/graph/**, src/bricksmith/dab/**, src/bricksmith/runner/**"
timestamp: "2026-12-06T12:00:00-03:00"
audience: both
authority: current
---

# 5. From task classes to job tasks

The previous lessons set up the tools, a remote session, a bundle and the folders. This one follows a single
task class through three shapes: a class in a file, a node in the dependency graph, and a task in a deployed
job.

## 1. A class in a file

```python
# examples/shared_schema/catalogs/demo/ml/features.py
from bricksmith.tasks import Task


class CustomerFeatures(Task):
    operations = ("overwrite",)

    def run(self, ctx):
        snapshots = ctx.read("customer_snapshots")
        ctx.write("customer_features", snapshots.withColumn(...))
```

The folder gives the scope (`demo.ml`), the class name gives the task name in snake case
(`customer_features`), and `run` does the work. Class attributes are the declaration; they must be literals,
because discovery parses the file instead of importing it.

## 2. A node in the graph

Discovery reads every task file, finds the literal `ctx.read("customer_snapshots")` and links the task to the
one that writes `customer_snapshots`. You declared no dependency; it was inferred from the code:

```bash
uv run bricksmith tasks graph --project examples/shared_schema --json   # every task, output and edge
uv run bricksmith tasks validate --project examples/shared_schema       # exit 4 on graph errors
```

Each edge in the JSON names its `producer`, its `consumer`, the file and line of the read and
`"provenance": "inferred"`. A computed table name cannot be inferred and must be declared through `reads`; the
[tasks guide](../how-to/tasks-and-graph.md) lists what discovery follows.

## 3. A task in a job

A job in `bricksmith.toml` selects tasks from the graph; the bundle loader (lesson 3) turns each selected task
into a job task and each graph edge between them into a `depends_on`. Using the scratch copy from lesson 3,
add a second job that ends in a workflow task:

```toml
[jobs.report]
select = ["demo.ml.sales_monthly", "demo.ml.sales_report", "demo.ml.publish_sales_report"]
```

```bash
uv run bricksmith bundle resources --project <scratch copy>
```

```text
job monthly (monthly)  schedule=0 0 3 1 * ? UTC
  bricksmith demo_ml_customer_snapshots  <- -
  bricksmith demo_ml_customer_features  <- demo_ml_customer_snapshots
job report (report)
  bricksmith demo_ml_sales_monthly  <- -
  bricksmith demo_ml_sales_report  <- demo_ml_sales_monthly
  notebook   demo_ml_publish_sales_report  <- demo_ml_sales_report
```

- The job task key derives from the task id (`demo.ml.customer_features` → `demo_ml_customer_features`).
- A bricksmith task runs `bricksmith-run` from the deployed wheel with the project path, the bundle target and
  its own id, so the job runs the same code you planned locally in lesson 2. A failed task fails its job task.
- `PublishSalesReport` derives from `Notebook`, a workflow base: it writes nothing, waits for `sales_report`
  through `after`, and becomes a notebook job task. A local run plans it as skipped.
- A job cannot silently lose a producer. Select `customer_features` without `customer_snapshots` and
  `bundle validate` fails with `missing_producer` until you add it or declare how the other job provides it.

Deploy with the review-then-apply steps of lesson 3 on your Free workspace, and remove the trial afterwards.
The [bundles guide](../how-to/bundles-and-jobs.md) lists every workflow base and the cross-job contracts.

Next: [the how-to guides](../how-to/index.md), one capability per page.
