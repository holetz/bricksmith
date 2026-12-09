"""Model task declarations and the helpers that run train, evaluate and predict inside their tasks.

A ``Train``, ``Evaluate`` or ``Predict`` task (``bricksmith.tasks``) declares ``model``, ``spec`` and the
other model attributes; its kind is its role and the graph treats it like any other task. Evaluate and
predict tasks must pin an explicit ``version`` or ``alias``. The helpers take the running task
(``train_task(ctx, self, ...)``). Tracking clients come from ``Clients(ctx.execution)`` unless injected.

A ``segmented`` task runs once per segment (the node's ``segment`` variant): the helpers keep that segment's
rows, register under ``<catalog>.<schema>.<model>__<segment>`` and render ``{segment}`` in output names.
When the table I/O has no Spark session (a local run), outputs are written as plain rows.
"""

from __future__ import annotations

import inspect
import json
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.mlops.adapter import ModelAdapter, get_adapter
from bricksmith.mlops.errors import ModelError
from bricksmith.mlops.scoring import DEFAULT_BANDS, band_table, evaluate_frame, predict_frame
from bricksmith.mlops.spec import ModelSpec, find_project_root, load_spec_file, parse_spec, segment_model_name
from bricksmith.mlops.store import ModelStore, check_selector, registered_name
from bricksmith.mlops.training import TrainResult, evaluate_rows, predict_rows, train_model
from bricksmith.mlops.validate import rows_from
from bricksmith.tasks.declaration import PLACEHOLDER

if TYPE_CHECKING:
    from collections.abc import Mapping

    from bricksmith.clients import Clients
    from bricksmith.tasks.declaration import TaskDeclaration

MODEL_TASK_KEY = "model_task"
MODEL_ROLES = ("train", "evaluate", "predict")
EXPERIMENT_PARAMETER = "mlflow_experiment"
METRIC_DDL = "model STRING, model_version INT, split STRING, metric STRING, value DOUBLE"
BAND_DDL = (
    "model STRING, model_version INT, split STRING, band INT, lower DOUBLE, upper DOUBLE, "
    "rows BIGINT, events BIGINT, event_rate DOUBLE"
)
#: The variant parameter of a segmented model task: one graph node per segment.
SEGMENT_PARAMETER = "segment"
_FIELDS = ("model", "role", "spec", "adapter", "alias", "version", "params", "card", "scope", "segmented")


@dataclass(frozen=True)
class ModelTask:
    """The static model declaration of a ``Train``, ``Evaluate`` or ``Predict`` task."""

    model: str
    role: str
    spec: str | Mapping[str, Any]
    adapter: str = "sklearn"
    alias: str | None = None
    version: int | None = None
    params: Mapping[str, Any] = field(default_factory=dict)
    card: Mapping[str, str] = field(default_factory=dict)
    scope: str | None = None
    segmented: bool = False

    def resolve(self, root: Path | str) -> ModelSpec:
        """Load the spec and require the same explicit model id."""
        spec = parse_spec(self.spec) if isinstance(self.spec, dict) else load_spec_file(Path(root) / str(self.spec))
        if spec.model != self.model:
            msg = f"task declares model {self.model!r} but its spec declares {spec.model!r}"
            raise ModelError(msg)
        return spec


def parse_model_task(options: Mapping[str, object]) -> ModelTask | None:
    """Return the declaration in a task's declaration options (validated), or None when it has none."""
    if MODEL_TASK_KEY not in options:
        return None
    data = options[MODEL_TASK_KEY]
    if not isinstance(data, dict):
        msg = f"{MODEL_TASK_KEY} must be a mapping"
        raise ModelError(msg)
    unknown = set(data) - set(_FIELDS)
    if unknown:
        msg = f"{MODEL_TASK_KEY} has unknown keys: {', '.join(sorted(unknown))}"
        raise ModelError(msg)
    role = data.get("role")
    if role not in MODEL_ROLES:
        msg = f"{MODEL_TASK_KEY}.role must be one of {', '.join(MODEL_ROLES)}, got {role!r}"
        raise ModelError(msg)
    model, spec = data.get("model"), data.get("spec")
    if not isinstance(model, str) or not model.isidentifier():
        msg = f"{MODEL_TASK_KEY}.model must be an explicit identifier, got {model!r}"
        raise ModelError(msg)
    if not isinstance(spec, (str, dict)):
        msg = f"{MODEL_TASK_KEY}.spec must be a path relative to the project root or an inline mapping"
        raise ModelError(msg)
    segmented = data.get("segmented", False)
    if not isinstance(segmented, bool):
        msg = f"{MODEL_TASK_KEY}.segmented must be True or False, got {segmented!r}"
        raise ModelError(msg)
    alias, version = data.get("alias"), data.get("version")
    if role == "train":
        if alias is not None or version is not None:
            msg = "a train task creates versions; it cannot pin an alias or version"
            raise ModelError(msg)
    else:
        alias, version = check_selector(alias, version)  # an explicit selector is mandatory; never latest
    return ModelTask(
        model,
        str(role),
        spec,
        str(data.get("adapter", "sklearn")),
        alias,
        version,
        data.get("params") or {},
        data.get("card") or {},
        data.get("scope"),
        segmented,
    )


def segment_variants(declared: ModelTask, spec: ModelSpec) -> tuple[dict[str, str], ...]:
    """Return one ``{"segment": name}`` variant per segment the task runs for.

    Train and evaluate run for the segments with a model; predict runs for every segment, the pass-through
    ones included (they pass their rows through with null scores).
    """
    names = spec.segment_names() if declared.role == "predict" else spec.segment_names(passthrough=False)
    return tuple({SEGMENT_PARAMETER: name} for name in names)


def expand_segments(declaration: TaskDeclaration, root: Path | str) -> TaskDeclaration:
    """Return ``declaration`` with one variant per segment when its model task is ``segmented``, else unchanged."""
    declared = parse_model_task(declaration.options)
    if declared is None or not declared.segmented:
        return declaration
    if declaration.variants:
        msg = "a segmented model task takes its variants from the spec's segments; remove variants"
        raise ModelError(msg)
    variants = segment_variants(declared, declared.resolve(root))
    if not variants:
        which = "segments" if declared.role == "predict" else "segments with a model (all are passthrough)"
        msg = f"segmented is set but model {declared.model!r} declares no {which}"
        raise ModelError(msg)
    return replace(declaration, variants=variants)


def model_task(task: object) -> tuple[ModelTask, ModelSpec]:
    """Return the declaration and resolved spec of the running ``Train``, ``Evaluate`` or ``Predict`` task."""
    from bricksmith.tasks.declaration import TaskDeclaration  # noqa: PLC0415

    cls = task if isinstance(task, type) else type(task)
    declared = getattr(cls, "declaration", None)
    parsed = parse_model_task(declared.options) if isinstance(declared, TaskDeclaration) else None
    if parsed is None:
        msg = f"{cls.__name__!r} is not a Train, Evaluate or Predict task"
        raise ModelError(msg)
    source = inspect.getsourcefile(cls)
    return parsed, parsed.resolve(find_project_root(source) if source else Path.cwd())


def _rows(frame: Any) -> list[dict[str, Any]]:  # noqa: ANN401
    return rows_from(frame.collect()) if hasattr(frame, "collect") else rows_from(frame)


def _store(ctx: Any, clients: Clients | None) -> ModelStore:  # noqa: ANN401
    from bricksmith.clients import Clients as RealClients  # noqa: PLC0415

    return ModelStore.from_clients(clients or RealClients(ctx.execution))


def name_from_physical(physical: str, model: str) -> str:
    """Return ``<catalog>.<schema>.<model>`` from a physical table name of the model's scope."""
    parts = physical.split(".")
    if len(parts) < 3:  # noqa: PLR2004
        msg = f"cannot derive the registry scope from {physical!r}"
        raise ModelError(msg)
    return ".".join([*parts[:2], model])


def _segment(ctx: Any, declared: ModelTask) -> str | None:  # noqa: ANN401
    """Return the segment this node runs for (its ``segment`` variant), or None for an unsegmented task."""
    if not declared.segmented:
        return None
    segment = (getattr(ctx, "variant", None) or {}).get(SEGMENT_PARAMETER)
    if not isinstance(segment, str) or not segment:
        msg = f"model {declared.model!r} is segmented, but this run carries no {SEGMENT_PARAMETER!r} variant"
        raise ModelError(msg)
    return segment


def _name(ctx: Any, declared: ModelTask, segment: str | None = None) -> str:  # noqa: ANN401
    """Return the registered name: the declared ``scope`` through the context mapping, else the task's output scope.

    A segment's model is registered as ``<model>__<segment>`` in the same scope.
    """
    model = segment_model_name(declared.model, segment) if segment else declared.model
    if declared.scope:
        return registered_name(ctx.execution, declared.scope, model)
    return name_from_physical(ctx.entry.targets[0].physical, model)


def _render(ctx: Any, name: str) -> str:  # noqa: ANN401
    """Fill ``{parameter}`` placeholders of an output name from the node's variant (``runs_{segment}``)."""
    variant = getattr(ctx, "variant", None) or {}
    return PLACEHOLDER.sub(lambda m: str(variant.get(m.group(1), m.group(0))), name)


def _only(frame: Any, segment: str | None) -> Any:  # noqa: ANN401
    """Keep the rows of ``segment`` (a Spark filter on a DataFrame, a list otherwise); everything without one."""
    if segment is None:
        return frame
    if hasattr(frame, "mapInPandas"):
        from pyspark.sql import functions as f  # noqa: PLC0415  # pyright: ignore[reportMissingImports]

        return frame.filter(f.col(SEGMENT_PARAMETER) == segment)
    return [r for r in _rows(frame) if r.get(SEGMENT_PARAMETER) == segment]


def _experiment(ctx: Any) -> str:  # noqa: ANN401
    value = ctx.execution.parameters.get(EXPERIMENT_PARAMETER)
    if not isinstance(value, str) or not value:
        msg = f"set the context parameter {EXPERIMENT_PARAMETER!r} to the tracking experiment path"
        raise ModelError(msg)
    return value


def _local(ctx: Any) -> bool:  # noqa: ANN401
    """Whether the table I/O has no Spark session, so outputs are written as plain rows."""
    return getattr(ctx.io, "spark", None) is None


def _output(ctx: Any, rows: list[dict[str, Any]], ddl: str) -> Any:  # noqa: ANN401
    columns = [c.split()[0] for c in ddl.split(", ")]
    if _local(ctx):
        return [{c: r[c] for c in columns} for r in rows]
    return ctx.io.spark.createDataFrame([tuple(r[c] for c in columns) for r in rows], ddl)


def train_task(  # noqa: PLR0913 - the task passes its reads and output explicitly
    ctx: Any,  # noqa: ANN401
    task: object,
    training: Any,  # noqa: ANN401
    provenance: Any,  # noqa: ANN401
    *,
    output: str,
    clients: Clients | None = None,
    adapter: ModelAdapter | None = None,
) -> TrainResult:
    """Train the declared model on ``training`` rows, log the run with the dataset provenance and write its record.

    A segmented task trains on its segment's rows only; the run is tagged with the segment and the record
    carries a ``segment`` column. The run is not registered: registration and promotion are deliberate steps
    (``bricksmith model ...``).
    """
    declared, spec = model_task(task)
    segment = _segment(ctx, declared)
    stamps = {
        str(p["dataset"]): {
            "config": p["config"],
            "fingerprint": p["fingerprint"],
            "inputs": json.loads(p["inputs"]),
            "rows": json.loads(p["counts"]).get("rows"),
        }
        for p in _rows(provenance)
        if p["model"] == spec.model
    }
    result = train_model(
        _store(ctx, clients),
        adapter or get_adapter(declared.adapter),
        spec,
        _rows(_only(training, segment)),
        experiment=_experiment(ctx),
        params=declared.params,
        datasets=stamps,
        card=declared.card,
        segment=segment,
    )
    meta = result.metadata
    row = {
        "model": spec.model,
        **({SEGMENT_PARAMETER: segment} if segment else {}),
        "run_id": result.run_id,
        "experiment": result.experiment,
        "registered_name": _name(ctx, declared, segment),
        "training_fingerprint": stamps.get("training", {}).get("fingerprint", ""),
        "metrics": json.dumps(meta.to_dict()["metrics"], sort_keys=True),
        "code_revision": meta.code_revision,
        "trained_at": meta.trained_at,
    }
    ddl = ", ".join(f"{c} STRING" for c in row)
    ctx.write(_render(ctx, output), _output(ctx, [row], ddl))
    return result


def evaluate_task(  # noqa: PLR0913 - the task passes its reads and output explicitly
    ctx: Any,  # noqa: ANN401
    task: object,
    training: Any,  # noqa: ANN401
    *,
    output: str,
    clients: Clients | None = None,
    adapter: ModelAdapter | None = None,
    split: str = "evaluation",
    bands_output: str | None = None,
    bands: int = DEFAULT_BANDS,
) -> dict[str, float | None]:
    """Evaluate the pinned model on the ``split`` rows of ``training`` and write one row per metric.

    A Spark DataFrame is scored on the executors and the metrics (accuracy, auc, ks, log_loss, positive_rate, rows)
    are Spark aggregations; the population is never collected. With ``bands_output`` the score-band summary
    (``bands`` equal-width bands on ``[0, 1]``) is written as well. A list of rows keeps the driver path.
    A segmented task evaluates its segment's model on its segment's rows.
    """
    declared, spec = model_task(task)
    segment = _segment(ctx, declared)
    name = _name(ctx, declared, segment)
    training = _only(training, segment)
    if hasattr(training, "mapInPandas"):
        from pyspark.sql import functions as f  # noqa: PLC0415  # pyright: ignore[reportMissingImports]

        resolved, metrics, summary = evaluate_frame(
            _store(ctx, clients), adapter or get_adapter(declared.adapter), spec,
            training.filter(f.col("split") == split),
            name=name, alias=declared.alias, version=declared.version, bands=bands,
        )  # fmt: skip
        table = [
            {"model": spec.model, "model_version": resolved.version, "split": split, "metric": k, "value": v}
            for k, v in sorted(metrics.items())
        ]
        ctx.write(_render(ctx, output), _output(ctx, table, METRIC_DDL))
        if bands_output is not None:
            rows = band_table(spec.model, resolved.version, split, summary)
            ctx.write(_render(ctx, bands_output), _output(ctx, rows, BAND_DDL))
        return metrics
    rows = [r for r in _rows(training) if r.get("split") == split]
    resolved, metrics = evaluate_rows(
        _store(ctx, clients), adapter or get_adapter(declared.adapter), spec, rows,
        name=name, alias=declared.alias, version=declared.version,
    )  # fmt: skip
    table = [
        {"model": spec.model, "model_version": resolved.version, "split": split, "metric": k, "value": v}
        for k, v in sorted(metrics.items())
    ]
    ctx.write(_render(ctx, output), _output(ctx, table, METRIC_DDL))
    return metrics


def passthrough_frame(spec: ModelSpec, frame: Any) -> Any:  # noqa: ANN401
    """Return ``frame`` (one pass-through segment's rows) with the prediction columns and null scores."""
    from pyspark.sql import functions as f  # noqa: PLC0415  # pyright: ignore[reportMissingImports]

    return frame.select(
        *spec.key, spec.snapshot,
        f.lit(None).cast("double").alias("score"), f.lit(None).cast("int").alias("prediction"),
        f.lit(spec.model).alias("model"), f.lit(None).cast("int").alias("model_version"),
    )  # fmt: skip


def passthrough_rows(spec: ModelSpec, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return one pass-through segment's rows with the prediction columns and null scores."""
    return [
        {
            **{c: r[c] for c in (*spec.key, spec.snapshot)},
            "score": None,
            "prediction": None,
            "model": spec.model,
            "model_version": None,
        }
        for r in rows
    ]


def predict_task(  # noqa: PLR0913 - the task passes its reads and output explicitly
    ctx: Any,  # noqa: ANN401
    task: object,
    prediction: Any,  # noqa: ANN401
    *,
    output: str,
    clients: Clients | None = None,
    adapter: ModelAdapter | None = None,
) -> int:
    """Predict ``prediction`` rows with the pinned model.

    Output columns: key, snapshot, score, prediction, model, model_version.

    A segmented task predicts its segment's rows with its segment's model; a pass-through segment writes its
    rows with null score, prediction and version and resolves no model. A missing, ambiguous or incompatible
    model fails the task; nothing is fitted as a fallback.
    """
    declared, spec = model_task(task)
    segment = _segment(ctx, declared)
    prediction = _only(prediction, segment)
    target = _render(ctx, output)
    passthrough = segment is not None and spec.segment(segment).passthrough
    if hasattr(prediction, "mapInPandas"):
        if passthrough:
            scored = passthrough_frame(spec, prediction)
        else:
            scored = predict_frame(
                _store(ctx, clients), adapter or get_adapter(declared.adapter), spec, prediction,
                name=_name(ctx, declared, segment), alias=declared.alias, version=declared.version,
            )  # fmt: skip
        ctx.write(target, scored)
        return int(prediction.count())
    rows = _rows(prediction)
    if passthrough:
        result = passthrough_rows(spec, rows)
    else:
        result = predict_rows(
            _store(ctx, clients), adapter or get_adapter(declared.adapter), spec, rows,
            name=_name(ctx, declared, segment), alias=declared.alias, version=declared.version,
        )  # fmt: skip
    if _local(ctx) or not hasattr(prediction, "select"):
        ctx.write(target, result)
        return len(result)
    from pyspark.sql import types as t  # noqa: PLC0415  # pyright: ignore[reportMissingImports]

    base = prediction.select(*spec.key, spec.snapshot).schema.fields
    schema = t.StructType(
        [
            *base,
            t.StructField("score", t.DoubleType()),
            t.StructField("prediction", t.IntegerType()),
            t.StructField("model", t.StringType()),
            t.StructField("model_version", t.IntegerType()),
        ]
    )
    names = [f.name for f in schema.fields]
    ctx.write(target, ctx.io.spark.createDataFrame([tuple(o[n] for n in names) for o in result], schema))
    return len(result)
