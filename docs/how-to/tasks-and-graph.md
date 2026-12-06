---
type: how-to
title: "Tasks and the dependency graph"
description: "How to declare tasks and how bricksmith builds their dependency graph."
resource: "src/bricksmith/tasks/**, src/bricksmith/graph/**"
timestamp: "2026-12-06T12:00:00-03:00"
audience: both
authority: current
---

# Tasks and the dependency graph

A task is a Python class deriving from a bricksmith base, in a file under
`catalogs/<catalog>/<schema>/`. The two folders give the task its logical scope; anything below
them is free-form organization. Feature, training, prediction, monitoring and workflow tasks are
classes of the same tree and may share one schema.

## Declare a task

```python
# catalogs/main/sales/models/churn/predict.py
from bricksmith.tasks import Task


class PredictChurn(Task):
    name = "predict_churn"  # defaults to the class name in snake case
    outputs = "churn_scores"  # defaults to the task name
    reads = "churn_runs"  # another task's output, same scope
    external = "vendor.public.rates"  # produced outside the project
    state = "churn_scores"  # an earlier window of an output
    operations = ("merge",)  # the write operations run performs

    def run(self, ctx):
        features = ctx.read("customer_features")  # inferred: no need to declare it
        previous = ctx.read_state("churn_scores")
        ...
```

`Task` is the root base: `run(self, ctx)` does the work and the class attributes are the
declaration. Besides the ones above, `variants` expands the task once per parameter mapping,
`enabled = False` keeps it in the graph without running it, `static = True` marks an output that is
computed once, `after` orders it after other tasks (ids, or names in the same schema) without a data
edge, `ops` declares its sizes for [budgets](operations.md), `external_sinks` the external resources it writes
([external I/O](external-io.md)) and `protected = True` requires an explicit grant to write its outputs.

Attribute values must be literals, because discovery parses the file and never imports it. The
same validation runs on the parsed literals and again when the class is imported, so a missing or
invalid attribute fails with the same message in both places.

There is no `kind` attribute. The kind is the nearest built-in base in snake case (`task`,
`merge_table`, `notebook`, `train`); `bricksmith tasks list` and the graph JSON show it. Writing
tables is easier with the [table bases](writes.md), which own `build`, the schema check and the write.

## Bases and extension

The built-in bases are the data objects ([writes](writes.md)): `OverwriteTable`, `StaticTable`,
`SliceTable`, `MergeTable`, `AppendTable`, `Scd2Table`, `View`, `MaterializedView`, `MetricView` and
`SqlFunction`; the [feature store](feature-store.md)'s `FeatureTable`; the
[Genie usage](genie-spaces.md#track-usage-and-feedback) base `GenieUsageTable`; the
[model dataset](model-datasets.md) and [model](models.md) bases `ModelDataset`, `Train`, `Evaluate` and
`Predict`; the monitor mixins `StabilityMonitor` ([stability](stability.md)) and `ModelMonitor`
([model monitoring](model-monitoring.md)); and the Databricks [workflow bases](bundles-and-jobs.md).
Built-in bases are abstract: only a concrete subclass is a task.

A project defines its own bases with shared defaults. Subclasses inherit every attribute and the
nearest class wins; `abstract = True` keeps a project base out of the graph and is not inherited:

```python
# catalogs/main/sales/silver.py
from bricksmith.tasks import MergeTable


class SilverTable(MergeTable):
    abstract = True
    on_empty = "skip"
    evolution = {}  # compatible schema changes are applied


class Customers(SilverTable):
    keys = ("customer_id",)
    schema = {"customer_id": "bigint", "name": "string"}

    def build(self, ctx):
        return ctx.read_external("raw.crm.customers").select("customer_id", "name")


class Orders(SilverTable):
    keys = ("order_id",)
    schema = {"order_id": "bigint", "customer_id": "bigint", "amount": "double"}

    def build(self, ctx):
        return ctx.read_external("raw.erp.orders").select("order_id", "customer_id", "amount")
```

Discovery resolves a base without importing it when the base is:

- a class of the same module;
- a class imported relatively (`from .bases import SilverTable`);
- a class imported from a project module under the project root (`from lib.bases import SilverTable`);
- a bricksmith base imported from `bricksmith.tasks` (`from bricksmith.tasks import MergeTable`).

Attributes are merged along the class's method resolution order, as Python does, so a diamond of
project bases reads the same statically and when imported.

A base discovery cannot follow, such as a class from a third-party package or a computed expression,
is the `unfollowed_base` error only when it hides the way to a task base: the chain reaches a bricksmith
base through it, it is a non-built-in name imported from bricksmith, or the class looks like a task
(declaration attributes, `run` or `build`) and so does a project base it follows. Any other class is
ignored, so helper classes over third-party bases (a pydantic model, a thread) can live in task files.

## References

| Form | Resolves to |
|---|---|
| `name` | an output in the task's own catalog and schema |
| `schema.name` | an output in another schema of the same catalog |
| `catalog.schema.name` | an output anywhere in the project |

A reference names an output, not a task. A short name never matches an output of another scope;
qualify it instead.

## What discovery infers

Discovery walks `run`, `build` and every `self.<method>(...)` they call, along the class chain, and
picks up literal calls to `ctx.read`, `ctx.read_external` and `ctx.read_state` on the method's
context parameter (the one after `self`). Helpers that receive the context are followed when they
are defined in the same module or imported relatively (`from .helpers import load`). Everything else
must be declared:

- A computed name (`ctx.read(f"totals_{region}")`) is reported as `dynamic_read`. It is an error
  until the task declares its reads.
- A context passed to a function discovery cannot follow is reported as `unfollowed_helper`.
- `super().build(ctx)` and `super().run(ctx)` are followed to the next project class in the linearization that
  defines the method, so the literal reads a parent class makes are inferred without redeclaring them. A `super()` call
  with no project class left to follow (the built-in base) is still `unfollowed_helper`.
- The literal SQL of `View`, `MaterializedView`, `SqlFunction` and `MetricView` is read for table references and
  `{{ref:<name>}}` placeholders; see [views and functions](writes.md#views-functions-and-metric-views).

## Variants

```python
class Totals(Task):
    outputs = "totals_{region}"
    variants = [{"region": "north"}, {"region": "south"}]

    def run(self, ctx):
        region = ctx.variant["region"]
        ...
```

This yields `main.sales.totals[region=north]` and `main.sales.totals[region=south]`, each owning
its own output.

## Project file

```toml
# bricksmith.toml
[tasks]
root = "catalogs"
exclude = ["*/drafts/*"]

[mappings.catalogs]
main = "dev_main"

[mappings.schemas]
sales = "sales_dev"

[[exemptions]]
rule = "missing_producer"
subject = "main.sales.report -> *"
reason = "producer lands with the next release"
expires = 2027-01-31
```

Mappings turn logical names into physical ones; they never change task identities. An exemption
needs an expiry date, and an expired exemption fails validation.

## Inspect and validate

```bash
bricksmith tasks list --project .
bricksmith tasks graph --project . --json    # the complete graph, stable JSON
bricksmith tasks validate --project .        # exit code 4 when the graph has errors
```

In Python, `bricksmith.graph.load_graph(".")` returns the same `TaskGraph`. It keeps every task,
output, edge and diagnostic even when the project is invalid, and `order()` gives a deterministic
run order. See the [specification](https://github.com/holetz/bricksmith/blob/quenching/specs/archive/9.md) for the diagnostic codes.

## Draw the graph

```bash
bricksmith tasks diagram --project . --output task-graph.html
```

`tasks diagram` writes one self-contained HTML file: data, styles and script are inline, so it opens
offline in any browser and can be shared as a single file. Tasks sit in layer columns: a task's
column is the length of its longest chain of data and `after` predecessors (temporal reads never
move it, and tasks caught in a cycle share the column after the deepest one). A read no task
produces, an external resource or an unresolved reference, is a dashed source node in the first
column. Ordering (`after`) edges are dashed and temporal edges dotted; hover an edge for its
reference.

In the page, drag nodes to rearrange them and double-click a node to annotate it. **Save**
downloads the page with the positions and notes inside it; **Export SVG** and **Export JSON** download
the drawing or the graph with its state; **Reset layout** puts every node back in its column.

The file carries a digest of its own content. Re-running the command replaces a file it generated
and nobody changed, but refuses (exit code 4) a file that was edited and saved, or that it did not
write, so annotations are never lost by accident. Pass `--force` to replace it anyway; the command
never merges an edited file's positions or notes into the new render.
