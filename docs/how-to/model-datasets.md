---
type: how-to
title: "Model datasets"
description: "How to build population, feature, label and training or prediction datasets as ordinary tasks."
resource: "src/bricksmith/mlops/**"
timestamp: "2026-12-09T15:00:00-03:00"
audience: both
authority: current
---

# Model datasets

Population, features, labels and training/prediction datasets are tasks of the `ModelDataset` base,
so they share the project's discovery, graph and runner with data, quality and monitoring tasks. A
model can live in the same schema as its feature tasks or in a dedicated one; nothing here depends on
a catalog, schema or folder name.

> **Deprecated builders.** The dataset builders on this page (`build_population`, `build_features`, `build_labels`,
> `build_training` and `build_prediction`, in `bricksmith.mlops.spark` and `bricksmith.mlops.reference`) are
> deprecated and emit a `DeprecationWarning`. They still work and nothing is removed in this release. Build new
> models with [model development stages](model-development.md): named samples of closings, an exclusion cascade
> that keeps excluded rows, and the [feature store](feature-store.md) spine for training and scoring. `ModelSpec`
> and the rest of this page (validation, fingerprints, the CLI) are unchanged. See
> [decision 0040](../decisions/0040-model-datasets-onto-stages.md).

## Explicit declaration

A model is described once in a spec file (TOML or JSON, `models/churn_v1.toml` in the examples) and
each dataset task points to it with its `model`, `role` and `spec` attributes:

```python
from bricksmith.mlops import dataset_spec
from bricksmith.mlops.spark import build_population
from bricksmith.tasks import ModelDataset


class ChurnPopulation(ModelDataset):
    outputs = ("churn_population", "churn_exclusions")
    model = "churn_v1"
    role = "population"
    spec = "models/churn_v1.toml"

    def run(self, ctx):
        spec = dataset_spec(self)  # the resolved spec of this task
        population, exclusions = build_population(ctx.read("customer_features"), spec)
        ctx.write("churn_population", population)
        ctx.write("churn_exclusions", exclusions)
```

- `model` is the identity: an explicit identifier. The spec must declare the same `model`,
  otherwise the task fails with `dataset_declaration`; a moved or swapped file never selects
  another model silently. `role` is `population`, `features`, `labels`, `training` or `prediction`;
  `spec` is a path relative to the project root, or an inline mapping. Dataset tasks replace their
  outputs (`operations = ("overwrite",)`) unless they declare other operations.
- Spec keys: `model`, `reference_date`, `columns` (`key`, `snapshot`, `feature_time`), `sample`
  (`fraction`, explicit integer `seed`), `segments` and `exclusions` (ordered `{name, where}`),
  ordered `features` (`name`, `type`), `label` (`name`, `type`, `maturity_days`), `split`
  (`train_until`, `evaluation_from`, `separate_keys`).
- A segment may also set `passthrough = true`: it has no model of its own. Segmented model tasks
  (see [per-segment models](models.md#one-model-per-segment)) give it a predict node that passes
  its rows through with null scores, and no train or evaluate node. Setting it changes the spec's
  config hash; leaving it out (or `false`) does not.
- Predicates: `{column, op, value}` with `eq ne lt le gt ge in is_null not_null`, plus `all`, `any`,
  `not`. A comparison with null is false.

## Construction

`bricksmith.mlops.spark` works on DataFrames; `bricksmith.mlops.reference` is the same logic over
lists of row dicts (the oracle in unit tests). The five `build_*` builders of both modules are deprecated (see the
note at the top); validation, fingerprints and provenance are not.

- `build_population` keeps the keys whose seeded hash fraction (first 32 bits of
  `sha256("<seed>:<key>")` over 2^32) is below the sample fraction, then records every excluded row
  with its first matching reason (`model`, key, snapshot, `exclusion_reason`) and assigns the first
  matching segment to the others. In the row reference, the reason and the segment come from the exclusion
  cascade of model development stages (`bricksmith.mlops.stages.rows.first_rule`); the Spark builder computes
  the same first match.
- `build_features` / `build_labels` project the contract (types cast, order kept; the label also
  gets `label_time = snapshot + maturity_days`).
- `build_training` joins on key and snapshot, adds `split`, drops rows in the gap between the
  windows; immature labels are kept unless `drop_immature=True`, so validation can diagnose them.
- `build_prediction` takes the `as_of` snapshot and only features observed by then.
- `provenance_frame` and `resolve_fingerprint` record model, dataset, fingerprint, config hash, input
  table versions and counts in a table written by the training task.

## Validation and fingerprint

`validate_frame(df, spec)` (or `validate_dataset(spec, rows, columns=...)` offline) returns a report
with these codes; `report.require()` raises `DatasetValidationError`, so a training task stops before
fitting: `feature_missing`, `feature_unexpected`, `feature_type`, `feature_order`, `immature_label`,
`label_missing`, `snapshot_after_reference`, `feature_after_reference`, `label_after_reference`,
`feature_after_snapshot`, `split_window`, `split_time_overlap`, `split_label_overlap`,
`split_key_overlap`. `fingerprint(spec, inputs, role=...)` hashes the canonical configuration and
the input table versions; inputs without a version are listed as `unpinned`.
Spark validation collects only the projected key, time, label and split columns.

## CLI and examples

```bash
bricksmith dataset validate --project examples/shared_schema [--model churn_v1] [--json]
bricksmith dataset describe --project examples/shared_schema
```

Both are offline. `validate` exits 4 on findings: graph errors, a bad spec, a model id mismatch,
conflicting specs, two tasks with the same model and role, and a training or prediction task that
does not (transitively) read its population, features and labels tasks. `examples/shared_schema`
has two models and their datasets next to feature and quality tasks in one schema;
`examples/dedicated_scope` puts the data tasks and the churn model in separate schemas. Both use
synthetic data written by a task, so they run through `bricksmith run` unchanged.
