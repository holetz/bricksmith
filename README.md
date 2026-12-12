# bricksmith

A Python library, project template and optional Claude Code plugin for Databricks data projects.

A bricksmith project is a folder tree: catalogs, schemas and tasks are discovered from where they
live, task dependencies are inferred from the code that reads them, and Databricks bundle
resources (jobs, schemas, volumes) are built natively in Python — nothing is generated to YAML.
The same library grows to include a column registry with a naming grammar, a model development
flow and data and model monitoring, with agent skills that cover the work end to end.

> **Status:** pre-release; nothing published; the offline gate is green and remote proof on the
> Free profile exists up to model registration. See the [roadmap](docs/vision/roadmap.md),
> the [release-readiness matrix](docs/project/evidence/release-readiness.md) and the
> [development epic](https://github.com/holetz/bricksmith/blob/quenching/specs/5.md).

## One library, growing capabilities

`bricksmith` ships as one Python distribution with one version and release. Internal modules
organize related code; capabilities share abstractions and integrate where useful.

| Capability | Purpose |
|---|---|
| Framework and bundle integration | Discovery, tables, tasks, jobs, the dependency runner and native bundle resources. |
| Registry | Column registry and naming grammar checks that run without Spark. |
| MLOps | Samples, slices, exclusions, the model chain and MLflow on Unity Catalog. |
| Monitoring | Binning, PSI/CSI, discrimination, calibration and alert rules. DataFrame in, DataFrame out. |
| Portal and desktop | A local or Databricks App web portal over a project's fronts (work, runs, jobs, monitoring, AI), project-added panels, LLM providers and an optional tray app. See the [portal](docs/how-to/portal.md), [adoption guide](docs/how-to/portal-adoption.md) and [desktop app](docs/how-to/desktop.md). |

Data, MLOps and monitoring tasks use the same discovery, dependency graph and runner. A task is
a class: its bricksmith base describes its behavior; its location defines its catalog and schema. A model training task
can live beside feature preparation and monitoring tasks in the same scope. A project may choose
dedicated scopes for these tasks, but the framework does not require them or derive a scope from
the task type.

For example, a schema may contain all of these tasks together:

```text
catalogs/analytics/customer/
  features.py
  train_model.py
  predictions.py
  monitor_predictions.py
```

A task in `features.py` might read:

```python
from bricksmith.tasks import MergeTable


class CustomerFeatures(MergeTable):
    keys = ("customer_id",)
    schema = {"customer_id": "bigint", "orders": "bigint"}

    def build(self, ctx):
        orders = ctx.read("orders")  # a dependency, inferred without importing the file
        return orders.groupBy("customer_id").count().withColumnRenamed("count", "orders")
```

Attributes are literals, so discovery reads them statically; projects add their own bases (a shared
`SilverTable(MergeTable)` with defaults) and Databricks job tasks such as notebooks and conditions
are classes in the same graph. See [tasks and the dependency graph](docs/how-to/tasks-and-graph.md).

This is the layout contract; task discovery reads it statically. The [template](docs/how-to/template.md)
and the [examples](examples/) show both shared and dedicated scopes. Heavy external integrations are
optional dependency extras within `bricksmith`; installing a capability does not require a
separate bricksmith wheel.
See [decision 0009](docs/decisions/0009-one-library-shared-task-scopes.md).

Development uses generic behavioral requirements and independently designed examples and tests.
The [capability review](docs/project/capability-review.md) feeds the epic without carrying private
source code, vocabulary or history into the library. See
[decision 0010](docs/decisions/0010-behavior-derived-independent-development.md).

## Layout

```
src/bricksmith/ the library and its internal modules
tests/          library tests and the leak gate
scripts/        setup, the leak gate and the full gate
docs/           roadmap, decision records and how-to guides
template/       the static copier template for a new data project
examples/       four example projects (shared schema, dedicated scope, model flow, governance)
plugins/bricksmith-omnigent/  read-only agent bundles
desktop/        the optional tray app
jvm/            the JVM feature kernel
```

See the [project template](docs/how-to/template.md).
The three delivery contracts and installation/update proofs are specified in
[delivery contracts](docs/project/delivery-contracts.md). Additional agent adapters are extensions.

## Start a project

Render the [project template](docs/how-to/template.md) and follow the
[quickstart](docs/tutorials/quickstart.md): from a built wheel to a deployed job.

## Development

```bash
scripts/setup.sh          # hooks, uv sync, denylist check — once per clone
uv run ruff check && uv run ruff format --check
uv run pyright
uv run pytest
scripts/verify_repo.sh    # the full gate in one command
```

Commits and pushes go through a leak gate (`scripts/leak_check.py`): generic patterns plus a
private denylist kept outside the repository. See
[decision 0003](docs/decisions/0003-private-first-with-a-leak-gate.md).

For remote tests, configure [.env.example](.env.example) as an ignored `.env`. It can register
both a primary Free Edition profile and a supplementary corporate profile, with explicit test
destinations. Select one environment per run; the library will not load dotenv or authenticate
on import. `bricksmith env check` runs the staged preflight of the selected profile and context. See
[test setup and proof stages](docs/project/databricks-tests.md).

## License

[MIT](LICENSE).
