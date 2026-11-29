# Changelog

Every release records its functional and security changes here, newest first. Entries use the
release version as a level-two heading (`## 0.1.0`); security fixes link their advisory.

## Unreleased

Nothing has been released yet. See the [roadmap](docs/vision/roadmap.md) for the delivery waves.

- Model monitoring has workspace operations: `ModelOperations` reads status, series, alerts, actions and runs over a SQL
  warehouse, appends alert actions as the rows `model-monitoring act` builds, and replays alerts from stored rows, behind
  one `Operations` protocol the stability operations also satisfy.
- Tasks are classes: subclass a bricksmith base (`Task`, the `Table` strategies, `View`, `MaterializedView`,
  `MetricView`, `SqlFunction`, `FeatureTable`, `ModelDataset`, `Train`, `Evaluate`, `Predict`, the monitor mixins
  and the Databricks workflow task types) and declare it with literal class attributes. The `@task` decorator and
  the `metadata` mapping are removed, and `[[jobs.*.steps]]` in `bricksmith.toml` is replaced by workflow tasks
  ([decision 0024](docs/decisions/0024-class-based-tasks.md)).
- Tables declare their layout (`partition_by` or `cluster_by`), description, keys, checks, properties and
  governance, and `SliceTable` processes periods (`period`, `lag`, `--period`, `--today`).
