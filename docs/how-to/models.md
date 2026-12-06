---
type: how-to
title: "Models: training, registry and lifecycle"
description: "How to train, evaluate, register and promote models with ordinary tasks."
resource: "src/bricksmith/mlops/**"
timestamp: "2026-12-06T11:00:00-03:00"
audience: both
authority: current
---

# Models: training, registry and lifecycle

Train, evaluate and predict tasks are the `Train`, `Evaluate` and `Predict` bases, next to the dataset tasks of
[model datasets](model-datasets.md); they share discovery, the graph and the runner. Models are logged with
MLflow and registered on the Unity Catalog registry as `<catalog>.<schema>.<model>`. Install the `mlops` extra
(MLflow and scikit-learn).

## Declare the tasks

```python
from bricksmith.mlops.tasks import predict_task, train_task
from bricksmith.tasks import Predict, Train


class ChurnTrain(Train):
    outputs = "churn_training_run"
    model = "churn_v1"
    spec = "models/churn_v1.toml"
    params = {"C": 1.0}
    card = {"summary": "...", "owner": "..."}

    def run(self, ctx):
        train_task(ctx, self, ctx.read("churn_training"), ctx.read("churn_provenance"), output="churn_training_run")


class ChurnPredict(Predict):
    outputs = "churn_scores"
    model = "churn_v1"
    spec = "models/churn_v1.toml"
    alias = "champion"

    def run(self, ctx):
        predict_task(ctx, self, ctx.read("churn_prediction"), output="churn_scores")
```

The role is the base, not an attribute. The helpers take the running task (`self`) and read its declaration;
every model base replaces its outputs (`operations = ("overwrite",)`) unless the task declares others.

- `model` is the explicit identity (it must match the spec); `adapter` picks the model adapter (default
  `sklearn`; `logit` is the [statistical model](#a-statistical-model-with-a-coefficient-table)). `scope` (optional, `catalog.schema`) fixes the registry location through the context mapping;
  otherwise the schema of the task's first output is used.
- `Evaluate` and `Predict` tasks must name exactly one `alias` or `version`. Missing, both, or `latest`-style names are
  rejected when the project is read. Nothing resolves "latest" and nothing retrains as a fallback.
- The experiment path comes from the context parameter `mlflow_experiment` (or `--experiment` in the CLI).
- `predict_task` writes `<key>, <snapshot>, score, prediction, model, model_version`; `evaluate_task` writes
  `model, model_version, split, metric, value`; `train_task` writes one run record (run id, registered name,
  training fingerprint, metrics, code revision). Monitoring consumes the prediction table.
- **Scoring runs on the executors.** When the task reads a Spark DataFrame, `predict_task` loads the pinned version
  once on the driver and scores batch-wise with `mapInPandas`; the output is lazy and the population is never
  collected (the returned count is the input count). `evaluate_task` scores the same way and computes `accuracy`,
  `auc`, `ks`, `log_loss`, `positive_rate` and `rows` with Spark aggregations, equal to the row-based result within
  1e-9; `ks` and `auc` are empty when a class is absent. Pass `bands_output="<table>"` (and `bands=10`) to also
  write the score-band summary (`band, lower, upper, rows, events, event_rate`, equal-width bands on `[0, 1]`). A
  list of rows keeps the driver path and the adapter's own metrics. The cumulative KS/AUC window runs over the
  distinct scores, which is far smaller than the population but is single-partition.

## One model per segment

Set `segmented = True` on a `Train`, `Evaluate` or `Predict` task to train and serve one model per segment of the
spec. Discovery expands the task into one node per segment through the ordinary variant mechanism: the node id is
`<catalog>.<schema>.<task>[segment=<name>]`, and `{segment}` in `outputs` gives each node its own table.

```python
class OrdersTrain(Train):
    outputs = "orders_runs_{segment}"
    model = "orders_v1"
    spec = "models/orders_v1.toml"
    segmented = True

    def run(self, ctx):
        training, provenance = ctx.read("orders_training"), ctx.read("orders_provenance")
        train_task(ctx, self, training, provenance, output="orders_runs_{segment}")
```

- `Train` and `Evaluate` get a node per segment with a model; `Predict` gets a node per segment, including the
  segments declared `passthrough = true` in the spec ([model datasets](model-datasets.md)). A pass-through node
  resolves no model and writes the segment's rows with null `score`, `prediction` and `model_version`, so the
  segment outputs share one schema.
- The helpers read the segment from the node, keep only the rows whose `segment` column (written by
  `build_population`) equals it, and render `{segment}` in the output names they are given. Rows outside every
  segment (null `segment`) are not scored by a segmented task.
- Each segment is registered as its own model, `<catalog>.<schema>.<model>__<segment>`, with the same
  `bricksmith_model` identity, so aliases and versions are pinned per segment. Runs and versions carry the tag
  `bricksmith_segment`; the train record has a `segment` column.
- The model commands take `--segment <name>` for a segmented model and refuse without it:
  `bricksmith model train --model orders_v1 --segment north` plans that segment's train node, and `register`
  refuses a run trained for another segment (or for none).
- `segmented` cannot be combined with `variants`, and a spec with no segment to expand (or only pass-through
  segments, for train and evaluate) is reported as `invalid_declaration` when the project is read. Renaming a
  segment changes its node ids and its registered name.
- When the table I/O has no Spark session (a local run on `InMemoryTableIO`), the helpers write plain rows.

## What a run records

Training validates the dataset first (BS-11: leakage, immature labels, split overlap, feature contract), fits on the
`train` split and evaluates on `train` and `evaluation`. The run holds parameters, metrics, tags (model identity,
code revision, spec hash, feature contract, dataset fingerprints with Delta input versions, dependency versions) and
the artifact: an MLflow sklearn model with signature plus `bricksmith_model.json`, the source of the model card.
The tracking run is marked finished only after its persisted artifact inventory contains every
file of the adapter payload and metadata. An empty or incomplete upload, or an inventory lookup
failure, marks the run failed and raises `model_invalid`; lookup errors omit connection details
from the public message and retain the original exception as their cause. Inventory presence
does not prove artifact download or Unity Catalog registration; those require remote acceptance.
Where the listing omits uploaded files (Free Edition returns an empty list), each unlisted file is
verified by downloading it from the run and comparing its bytes with the local file; a download that
fails or differs still counts as not persisted. Unity Catalog registration on such a workspace stays
unavailable, because the client-side copy lists the model directory.

## A statistical model with a coefficient table

`adapter = "logit"` fits a binomial GLM with a logit link (an intercept plus the features in contract order,
booleans as 0/1) by Newton-Raphson on numpy. Install the `glm` extra (numpy); it needs neither scikit-learn nor
statsmodels. Parameters: `max_iter` (default 100), `tol` (largest coefficient step that ends the fit, default
1e-8) and `alpha` (confidence level `1 - alpha` of the intervals, default 0.05); any other key is refused.

Inference is Wald: the standard errors are the square roots of the inverse Fisher information at the estimate,
`z = estimate / std_error`, the p-value is two-sided normal and the interval is `estimate ± z(1 - alpha/2) ×
std_error`. The artifact holds `logit_model.json` (terms, estimates, covariance, fit facts) and
`coefficients.csv`:

| term | estimate | std_error | z | p_value | ci_lower | ci_upper |
| --- | --- | --- | --- | --- | --- | --- |

Because the training run uploads the whole artifact directory, every run logs the coefficient table under
`model/coefficients.csv`. Evaluation and prediction return the same metrics and outputs as the scikit-learn adapter.

The fit refuses (`model_invalid`) one-class labels, data the features separate (a linear predictor beyond ±30, where
coefficients have no finite estimate), collinear or constant features (singular information) and a fit that does
not converge in `max_iter` steps.

### Register and score a logit model

With mlflow installed (the `mlops` extra, which any registration needs), the saved artifact is also an MLflow
`python_function` model: an `MLmodel` with a signature (the contract features in order as inputs; `score` double and
`prediction` long as outputs), the parameters as the flavor's data and a self-contained loader module
(`logit_pyfunc`, numpy and pandas only) as its code, so the version loads where bricksmith is not installed.
Both adapters save with MLflow's uv project detection switched off, so a saved model never copies the working
directory's `uv.lock`, `pyproject.toml` or `.python-version`, and its requirements are the declared ones (logit) or
inferred from the model (scikit-learn), never a `uv export` of the project's lock.
`bricksmith model register` registers it like a scikit-learn model, and a registered version scores three ways:

- bricksmith's own path (`predict_rows`, `evaluate_rows`, the `Predict` task, Spark `predict_frame`), which loads
  `logit_model.json` with numpy;
- `mlflow.pyfunc.load_model("models:/<name>/<version>")` or
  `mlflow.pyfunc.spark_udf(spark, "models:/<name>/<version>", result_type="score double, prediction bigint")`;
- `predict_in_subprocess(store, resolved, rows, adapter="logit")`, a fresh interpreter that refuses an artifact
  trained with another adapter.

Proven offline: the flavor and its signature, scoring parity between the adapter and `mlflow.pyfunc`, registration and
fresh-process scoring on a local MLflow registry, and `spark_udf` scoring on local Spark. Unity Catalog registration
on a real workspace is unproven: Free Edition cannot register a model version.

## Lifecycle (CLI)

```bash
bricksmith model train    --model churn_v1 --experiment /Users/me/exp            # plan; --apply runs the tasks
bricksmith model register --model churn_v1 --run-id <run> --apply                 # new version
bricksmith model promote  --model churn_v1 --alias champion --version 1 --reviewer me --reason "..." --apply
bricksmith model rollback --model churn_v1 --alias champion --reviewer me --reason "..." --apply
bricksmith model retire   --model churn_v1 [--version 1] --apply
bricksmith model card     --model churn_v1 --alias champion      # or --file bricksmith_model.json (offline)
```

Mutating commands print a plan unless `--apply` is given. A promotion plan shows the evidence (metrics, code
revision, run), the tasks that follow the alias (their results change), the pinned ones (unchanged) and the
tasks downstream of them. Events and alias history are stored as tags, so rollback returns to the previous target.
Both fit Unity Catalog's limits (tag values of at most 256 characters, at most 50 tags per object): each review
event is its own version tag, with a long reason or reviewer shortened and marked `...`, and only the newest eight
are kept; each alias keeps one registered-model tag with its newest `[from, to]` changes. The full who and why of a
change lives in the target version's events, which the model card lists. Values written by earlier releases are
still read.
`retire` exits 4 and refuses while an `Evaluate`/`Predict` task still resolves to a retiring version, by pin or by
the current alias target; it removes aliases and marks versions retired but keeps training runs and artifacts.

## Idempotent retrain

Each training run makes a new MLflow run, and each registration makes a new version. A rerun with the same inputs
piles up duplicates unless the caller removes the stale ones first:

```python
store = ModelStore.from_clients(clients)
for stale in store.find_runs(experiment, bricksmith_model="churn_v1"):
    store.delete_run(stale)  # drops the run's registered versions too
run_id = train_model(store, adapter, spec, rows, experiment=experiment).run_id
version = register_run(store, name, "churn_v1", run_id)
```

- `find_runs(experiment, **tags)` returns the ids of the active runs whose tags equal every given value, newest
  first. An absent experiment returns `[]` and is not created. At least one tag is required, and a value with a
  single quote is refused, so the search never widens beyond exact matches.
- `delete_run(run_id, drop_versions=True, names=())` deletes the versions registered from the run, then the run, and
  returns the deleted `(name, version)` pairs. Unity Catalog cannot search versions by run, so `create_version`
  records each registered name on the run (`bricksmith_registered_models`); pass `names` for runs registered
  without that tag. A version that carries an alias is refused (`model_in_use`) before anything is deleted: move the
  alias or retire the version first. A run that no longer exists is a no-op; `drop_versions=False` keeps the
  versions.

Version deletion is proven with the offline fake only; Free Edition cannot register Unity Catalog versions, so the
live proof covers run search and run deletion.

## Artifacts and migration

Loading checks adapter, feature contract and python / scikit-learn / numpy major.minor against the recorded
dependencies. `predict_in_subprocess` does the same in a fresh interpreter. After an environment change,
`relog_model` re-logs a pinned version as a new version of the same identity, requires equal predictions on a
sample, and never moves aliases; promote the new version deliberately.

Limits: the training set is collected to the driver; the scikit-learn and logit adapters take numeric and boolean
features.

To evaluate every development sample and closing, and to render a technical document from the run's artifacts,
see [model evaluation and technical documentation](model-evaluation.md).
