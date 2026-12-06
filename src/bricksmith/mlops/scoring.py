"""Score and evaluate a pinned model on Spark executors; the population is never collected to the driver.

``predict_frame`` resolves and loads the pinned version once on the driver, ships the loaded model to the executors
inside a ``mapInPandas`` function and returns a lazy DataFrame of scores. ``evaluate_frame`` scores the same way and
computes the metrics, the Kolmogorov-Smirnov distance and the score-band summary with Spark aggregations: only
the small aggregate rows reach the driver. The row-based functions here (:func:`row_metrics`, :func:`row_bands`)
are the reference the Spark results must equal within ``TOLERANCE``.

PySpark and pandas are imported inside the functions, so importing this module stays light.
"""

from __future__ import annotations

import importlib
import math
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.mlops.adapter import contract_of
from bricksmith.mlops.errors import FeatureContractError
from bricksmith.mlops.training import TOLERANCE, load_model
from bricksmith.monitor.stats import groups_from_lists, ks_groups

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from bricksmith.mlops.adapter import Contract, ModelAdapter
    from bricksmith.mlops.spec import ModelSpec
    from bricksmith.mlops.store import ModelStore

__all__ = ["TOLERANCE", "evaluate_frame", "predict_frame", "row_bands", "row_metrics", "spark_bands", "spark_metrics"]

EPSILON = 1e-15
DEFAULT_BANDS = 10


def _sql() -> tuple[Any, Any]:
    return importlib.import_module("pyspark.sql.functions"), importlib.import_module("pyspark.sql.types")


def _require_columns(frame: Any, names: Sequence[str]) -> None:  # noqa: ANN401 - a Spark DataFrame
    missing = [n for n in names if n not in frame.columns]
    if missing:
        msg = f"the frame does not follow the feature contract: missing {', '.join(missing)}"
        raise FeatureContractError(msg)


def _clean_rows(batch: Any) -> list[dict[str, Any]]:  # noqa: ANN401 - a pandas frame
    """Plain row dicts with nulls as ``None``, like the rows of the driver path."""
    return batch.astype(object).where(batch.notna(), None).to_dict("records")


def _predict_batches(  # noqa: PLR0913, PLR0917 - everything the executor function closes over
    adapter: ModelAdapter,
    model: object,
    features: Contract,
    carry: Sequence[str],
    name: str,
    version: int,
) -> Any:  # noqa: ANN401 - a function over an iterator of pandas frames
    def run(batches: Any) -> Any:  # noqa: ANN401
        for batch in batches:
            if len(batch) == 0:
                continue
            out = adapter.predict(model, features, _clean_rows(batch))
            result = batch[list(carry)].copy()
            result["score"] = [float(o["score"]) for o in out]
            result["prediction"] = [int(o["prediction"]) for o in out]
            result["model"] = name
            result["model_version"] = int(version)
            yield result

    return run


def _score_batches(adapter: ModelAdapter, model: object, features: Contract, label: str) -> Any:  # noqa: ANN401
    def run(batches: Any) -> Any:  # noqa: ANN401
        import pandas as pd  # noqa: PLC0415  # pyright: ignore[reportMissingImports]

        for batch in batches:
            if len(batch) == 0:
                continue
            rows = _clean_rows(batch)
            out = adapter.predict(model, features, rows)
            yield pd.DataFrame(
                {
                    "label": [int(r[label]) for r in rows],
                    "score": [float(o["score"]) for o in out],
                    "prediction": [int(o["prediction"]) for o in out],
                }
            )

    return run


def _load(store: ModelStore, adapter: ModelAdapter, spec: ModelSpec, **selector: Any) -> tuple[Any, object]:  # noqa: ANN401
    resolved = store.resolve(selector.pop("name"), spec.model, **selector)
    with tempfile.TemporaryDirectory(prefix="bricksmith-load-") as tmp:
        model, _ = load_model(store, adapter, resolved, Path(tmp), contract=contract_of(spec))
    return resolved, model


def predict_frame(  # noqa: PLR0913 - explicit identity and selector
    store: ModelStore,
    adapter: ModelAdapter,
    spec: ModelSpec,
    frame: Any,  # noqa: ANN401 - a Spark DataFrame
    *,
    name: str,
    alias: str | None = None,
    version: int | None = None,
) -> Any:  # noqa: ANN401
    """Return a lazy DataFrame ``key, snapshot, score, prediction, model, model_version`` scored on the executors.

    The model is the pinned version (never latest, never fitted); a missing or incompatible model fails here, on
    the driver, before any batch runs.
    """
    _, types = _sql()
    features = contract_of(spec)
    carry = [*spec.key, spec.snapshot]
    _require_columns(frame, [*carry, *(n for n, _ in features)])
    resolved, model = _load(store, adapter, spec, name=name, alias=alias, version=version)
    base = frame.select(*carry).schema.fields
    schema = types.StructType(
        [
            *base,
            types.StructField("score", types.DoubleType()),
            types.StructField("prediction", types.IntegerType()),
            types.StructField("model", types.StringType()),
            types.StructField("model_version", types.IntegerType()),
        ]
    )
    scorer = _predict_batches(adapter, model, features, carry, resolved.model, resolved.version)
    return frame.select(*carry, *(n for n, _ in features)).mapInPandas(scorer, schema)


def _band_index(f: Any, score: Any, bands: int) -> Any:  # noqa: ANN401 - Spark Columns
    return f.least(f.floor(score * f.lit(float(bands))), f.lit(float(bands - 1))).cast("int")


def spark_metrics(scored: Any) -> dict[str, float | None]:  # noqa: ANN401
    """Return accuracy, auc, ks, log_loss, positive_rate and rows from a ``label, score, prediction`` DataFrame.

    Every number is a Spark aggregation; ties in the score count half for the AUC, like the row reference.
    """
    f, _ = _sql()
    window = importlib.import_module("pyspark.sql.window").Window
    label, score = f.col("label").cast("double"), f.col("score")
    clipped = f.least(f.greatest(f.when(label == 1.0, score).otherwise(1.0 - score), f.lit(EPSILON)), f.lit(1.0))
    totals = scored.agg(
        f.count(f.lit(1)).alias("n"),
        f.sum(label).alias("pos"),
        f.sum(f.when(f.col("prediction").cast("double") == label, 1).otherwise(0)).alias("correct"),
        f.sum(-f.log(clipped)).alias("loss"),
    ).collect()[0]
    n, pos = int(totals["n"] or 0), int(totals["pos"] or 0)
    if n == 0:
        return {"accuracy": None, "auc": None, "ks": None, "log_loss": None, "positive_rate": None, "rows": 0.0}
    neg = n - pos
    out: dict[str, float | None] = {
        "accuracy": totals["correct"] / n,
        "auc": None,
        "ks": None,
        "log_loss": float(totals["loss"]) / n,
        "positive_rate": pos / n,
        "rows": float(n),
    }
    if pos == 0 or neg == 0:
        return out
    groups = scored.groupBy("score").agg(f.sum(label).alias("p"), f.sum(f.lit(1.0) - label).alias("q"))
    ordered = window.orderBy("score").rowsBetween(window.unboundedPreceding, window.currentRow)
    cumulative = groups.select(
        "p",
        "q",
        f.sum("p").over(ordered).alias("cp"),
        f.sum("q").over(ordered).alias("cq"),
    )
    final = cumulative.agg(
        f.max(f.abs(f.col("cp") / f.lit(float(pos)) - f.col("cq") / f.lit(float(neg)))).alias("ks"),
        f.sum(f.col("p") * (f.col("cq") - f.col("q") + 0.5 * f.col("q"))).alias("wins"),
    ).collect()[0]
    out["ks"] = float(final["ks"])
    out["auc"] = float(final["wins"]) / (pos * neg)
    return out


def spark_bands(scored: Any, bands: int = DEFAULT_BANDS) -> list[dict[str, Any]]:  # noqa: ANN401
    """Return the score-band summary (``band, lower, upper, rows, events, event_rate``) computed in Spark."""
    f, _ = _sql()
    grouped = (
        scored.groupBy(_band_index(f, f.col("score"), bands).alias("band"))
        .agg(f.count(f.lit(1)).alias("rows"), f.sum(f.col("label").cast("long")).alias("events"))
        .orderBy("band")
        .collect()
    )
    return [_band_row(int(r["band"]), bands, int(r["rows"]), int(r["events"] or 0)) for r in grouped]


def _band_row(band: int, bands: int, rows: int, events: int) -> dict[str, Any]:
    return {
        "band": band,
        "lower": band / bands,
        "upper": (band + 1) / bands,
        "rows": rows,
        "events": events,
        "event_rate": events / rows,
    }


def row_bands(labels: Sequence[int], scores: Sequence[float], bands: int = DEFAULT_BANDS) -> list[dict[str, Any]]:
    """Return the reference score-band summary over plain lists (equal-width bands on ``[0, 1]``)."""
    counts: dict[int, list[int]] = {}
    for label, score in zip(labels, scores, strict=True):
        index = min(math.floor(score * bands), bands - 1)
        entry = counts.setdefault(index, [0, 0])
        entry[0] += 1
        entry[1] += int(label)
    return [_band_row(i, bands, c[0], c[1]) for i, c in sorted(counts.items())]


def row_metrics(labels: Sequence[int], scores: Sequence[float], predictions: Sequence[int]) -> dict[str, float | None]:
    """Return the reference accuracy, auc, ks, log_loss, positive_rate and rows over plain lists."""
    n = len(labels)
    if n == 0:
        return {"accuracy": None, "auc": None, "ks": None, "log_loss": None, "positive_rate": None, "rows": 0.0}
    pos = sum(labels)
    loss = -sum(math.log(min(max(s if y else 1 - s, EPSILON), 1.0)) for s, y in zip(scores, labels, strict=True))
    out: dict[str, float | None] = {
        "accuracy": sum(p == y for p, y in zip(predictions, labels, strict=True)) / n,
        "auc": None,
        "ks": None,
        "log_loss": loss / n,
        "positive_rate": pos / n,
        "rows": float(n),
    }
    if pos in (0, n):
        return out
    groups = groups_from_lists(scores, labels)
    out["ks"] = ks_groups(groups)
    positives = [s for s, y in zip(scores, labels, strict=True) if y == 1]
    negatives = [s for s, y in zip(scores, labels, strict=True) if y == 0]
    wins = sum((p > q) + 0.5 * (p == q) for p in positives for q in negatives)
    out["auc"] = wins / (len(positives) * len(negatives))
    return out


def evaluate_frame(  # noqa: PLR0913 - explicit identity, selector and outputs
    store: ModelStore,
    adapter: ModelAdapter,
    spec: ModelSpec,
    frame: Any,  # noqa: ANN401 - a Spark DataFrame with the labels
    *,
    name: str,
    alias: str | None = None,
    version: int | None = None,
    bands: int = DEFAULT_BANDS,
) -> tuple[Any, dict[str, float | None], list[dict[str, Any]]]:
    """Score ``frame`` on the executors; return the resolved model, the metrics and the score-band summary.

    Only aggregate rows (one row of totals, one per distinct score inside the Spark plan, one per band) are
    produced by Spark; the driver never holds the population.
    """
    _, types = _sql()
    features = contract_of(spec)
    _require_columns(frame, [spec.label.name, *(n for n, _ in features)])
    resolved, model = _load(store, adapter, spec, name=name, alias=alias, version=version)
    schema = types.StructType(
        [
            types.StructField("label", types.IntegerType()),
            types.StructField("score", types.DoubleType()),
            types.StructField("prediction", types.IntegerType()),
        ]
    )
    scorer = _score_batches(adapter, model, features, spec.label.name)
    scored = frame.select(spec.label.name, *(n for n, _ in features)).mapInPandas(scorer, schema).cache()
    try:
        return resolved, spark_metrics(scored), spark_bands(scored, bands)
    finally:
        scored.unpersist()


def band_table(model: str, version: int, split: str, summary: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Return the band summary as output rows tagged with the model identity and the split."""
    return [{"model": model, "model_version": version, "split": split, **row} for row in summary]
