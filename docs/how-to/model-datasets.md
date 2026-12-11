---
type: how-to
title: "Model datasets"
description: "How to build population, feature, label and training or prediction datasets as ordinary tasks."
resource: "src/bricksmith/mlops/**"
timestamp: "2026-12-11T13:30:00-03:00"
audience: both
authority: current
---

# Model datasets

Population, features, labels and training/prediction datasets are tasks of the `ModelDataset` base,
so they share the project's discovery, graph and runner with data, quality and monitoring tasks. A
model can live in the same schema as its feature tasks or in a dedicated one; nothing here depends on
a catalog, schema or folder name.

> **Build the datasets on stages.** Population, training and scoring datasets are built with
> [model development stages](model-development.md) (`bricksmith.mlops.stages`): named samples of closings, an
> exclusion cascade that keeps excluded rows, and the [feature store](feature-store.md) spine. The older builders
> (`build_population`, `build_features`, `build_labels`, `build_training` and `build_prediction`, in
> `bricksmith.mlops.spark` and `bricksmith.mlops.reference`) are deprecated and emit a `DeprecationWarning`; they
> still work and nothing is removed in this release. `ModelSpec` and the rest of this page (validation,
> fingerprints, the CLI) are unchanged. See [decision 0040](../decisions/0040-model-datasets-onto-stages.md).

## Explicit declaration

A model is described once in a spec file (TOML or JSON, `models/churn_v1.toml` in the examples) and
each dataset task points to it with its `model`, `role` and `spec` attributes:

```python
from bricksmith.mlops import dataset_spec
from bricksmith.mlops.stages import parse_development
from bricksmith.tasks import ModelDataset

SAMPLES = {
    "train": {"role": "train", "start": "2026-01-31", "end": "2026-01-31"},
    "evaluation": {"role": "out_of_time", "start": "2026-03-31", "end": "2026-03-31"},
    "live": {"role": "prediction", "start": "2026-03-31", "end": "2026-03-31"},
}


def development(task):
    """Return the development of this model: the spec's key and exclusions over closings of its snapshot column."""
    spec = dataset_spec(task)  # the resolved spec of this task
    return parse_development(
        {
            "model": spec.model,
            "entity_keys": list(spec.key),
            "closing": spec.snapshot,
            "as_of": "2026-04-30",  # the latest closing whose performance is observed
            "samples": SAMPLES,
            "label": {"name": spec.label.name, "horizon": 1, "definition": "churns within the next closing"},
            "exclusions": [{"name": rule.name, "where": dict(rule.where)} for rule in spec.exclusions],
        }
    )


class ChurnPopulation(ModelDataset):
    outputs = ("churn_population", "churn_exclusions")
    model = "churn_v1"
    role = "population"
    spec = "models/churn_v1.toml"

    def run(self, ctx):
        from bricksmith.mlops.stages.spark import apply_cascade, composition

        declared = development(self)
        spine = ctx.read("customer_features")  # one row per customer and closing, with the columns the rules read
        population = apply_cascade(spine, declared)  # every row stays, flagged by the first rule it meets
        ctx.write("churn_population", population)
        ctx.write("churn_exclusions", composition(population, declared))  # per closing and rule
```

The training task reads the population and the labels, and `build_abt(population, declared, "train", labels=labels)`
returns the rows of one sample with the excluded ones dropped; a label that is immature, missing or repeated stops
the build. The prediction task uses `build_abt(population, declared, "live", purpose="scoring")`, which keeps the
excluded rows with their `excluded` flag so a scoring task can filter them or let monitoring count them. The
complete tasks are in `examples/shared_schema/catalogs/demo/ml/churn.py`.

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

`bricksmith.mlops.stages.spark` works on DataFrames; `bricksmith.mlops.stages.rows` is the same logic over lists of
row dicts (the oracle in unit tests). The [stages page](model-development.md) declares samples, label and cascade;
the pieces a dataset task uses are:

- `apply_cascade(frame, development)` adds `exclusion_rules`, `exclusion_first` and `excluded` to every row; no row
  is dropped. `composition(population, development)` counts the excluded rows per closing and rule, which is the
  `*_exclusions` output. A seeded key sample has no stages equivalent: keep it as a filter on the spine
  (`sample_column(spec)` in `bricksmith.mlops.spark` is not deprecated).
- `build_abt(population, development, sample, labels=labels)` selects the closings of one named sample and attaches
  the labels. Training drops excluded rows; `purpose="scoring"` keeps them, flagged.
- Features and labels are plain projections of the contract (types cast, order kept; the label also gets
  `label_time = snapshot + maturity_days`), written by their own tasks and joined to the ABT on key and closing.
- `provenance_frame` and `resolve_fingerprint` (not deprecated) record model, dataset, fingerprint, config hash,
  input table versions and counts in a table written by the training task.

The five `build_*` builders of `bricksmith.mlops.spark` and `bricksmith.mlops.reference` still work but warn: they
select by a seeded hash fraction, record excluded rows in a separate table and split by `train_until` and
`evaluation_from`. Existing models can keep them while they migrate.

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
