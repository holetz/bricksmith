Tasks are classes: subclass a bricksmith base (`Task`, the `Table` strategies, `View`, `MaterializedView`,
`MetricView`, `SqlFunction`, `FeatureTable`, `ModelDataset`, `Train`, `Evaluate`, `Predict`, the monitor mixins
and the Databricks workflow task types) and declare it with literal class attributes. The `@task` decorator and
the `metadata` mapping are removed, and `[[jobs.*.steps]]` in `bricksmith.toml` is replaced by workflow tasks
([decision 0024](docs/decisions/0024-class-based-tasks.md)).
