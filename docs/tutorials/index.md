# `tutorials/` — learning path for newcomers

Ordered lessons for someone new to bricksmith or to Databricks development from a laptop. Read them in order:
each page builds on the previous one and ends with a link to the next. The [how-to guides](../how-to/index.md)
go deeper on each topic once the path is done.

The lessons use the example projects under [`examples/`](../../examples) offline. The few remote steps use
the explicit `free` environment of your own `.env` and a Databricks Free Edition workspace; nothing in the
path needs a corporate workspace.

## Pages

1. [Python tooling](python-tooling.md) — How the project is installed and checked with uv, ruff, pyright and pytest, and how optional extras keep the library light.
2. [Databricks Connect is not a deploy](databricks-connect.md) — How code on your laptop runs Spark on remote compute through Databricks Connect, and why that is not a deploy.
3. [Bundles from Python](bundles-from-python.md) — How a Databricks bundle gets its resources from Python code instead of YAML, and how to review a deploy before applying it.
4. [Repository layout](repository-layout.md) — Where tasks, configuration, registry, tests and bundle files live in a bricksmith project, and why the folders carry meaning.
5. [From task classes to job tasks](tasks-to-jobs.md) — How a task class becomes a node of the graph and then a job task with its dependencies.

The [quickstart](quickstart.md) is outside the path: it runs the whole route once on the project template, from a built wheel to a deployed job.
