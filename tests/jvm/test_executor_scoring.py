"""Executor-side scoring and evaluation equal the row-based result and never collect the population.

Runs on a classic local Spark session (no kernel JAR): ``uv run --isolated --with pyspark==4.0.1 pytest tests/jvm -q``.
"""
# ruff: noqa: ANN401, ARG001, ARG002, PT018 - Spark frames are untyped here; assertions use hand-derived literals

from __future__ import annotations

import math
import os
import random
import shutil
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.mlops.errors import FeatureContractError
from bricksmith.mlops.meta import ModelMetadata
from bricksmith.mlops.scoring import (
    TOLERANCE,
    evaluate_frame,
    predict_frame,
    row_bands,
    row_metrics,
    spark_bands,
    spark_metrics,
)
from bricksmith.mlops.spec import parse_spec
from bricksmith.mlops.store import ResolvedModel
from bricksmith.mlops.tasks import evaluate_task, predict_task
from bricksmith.mlops.training import predict_rows

if TYPE_CHECKING:
    from collections.abc import Iterator

POPULATION = 4000
SPEC = parse_spec(
    {
        "model": "scored_v1",
        "columns": {"key": ["entity"], "snapshot": "snapshot_date", "feature_time": "feature_time"},
        "features": [{"name": "x", "type": "double"}, {"name": "y", "type": "double"}],
        "label": {"name": "bad", "type": "int", "maturity_days": 30},
    }
)
SCHEMA = "entity bigint, snapshot_date date, feature_time date, x double, y double, bad int, split string"
NAME = "main.sandbox.scored_v1"


def synthetic(count: int = POPULATION) -> list[dict[str, Any]]:
    rnd = random.Random(289)  # noqa: S311 - seeded synthetic data
    rows = []
    for entity in range(count):
        x, y = rnd.gauss(0, 1), rnd.gauss(0, 1)
        risk = 1 / (1 + math.exp(-(1.2 * x - 0.8 * y)))
        rows.append(
            {
                "entity": entity,
                "snapshot_date": date(2026, 3, 31),
                "feature_time": date(2026, 3, 30),
                "x": round(x, 1),  # coarse values create many tied scores
                "y": round(y, 1),
                "bad": int(rnd.random() < risk),
                "split": "evaluation" if entity % 4 else "train",
            }
        )
    return rows


def make_adapter() -> Any:
    """A pure-Python adapter defined inside a function, so it travels to the executors by value."""

    class LogisticAdapter:
        name = "plain"

        def predict(self, model: Any, features: Any, rows: Any) -> list[dict[str, Any]]:
            for row in rows:
                if row["x"] is None or row["y"] is None:
                    msg = "null features"
                    raise FeatureContractError(msg)
            out = []
            for row in rows:
                score = 1 / (1 + math.exp(-(model["wx"] * row["x"] + model["wy"] * row["y"])))
                out.append({"score": score, "prediction": int(score >= 0.5)})
            return out

        def evaluate(self, model: Any, features: Any, label: str, rows: Any) -> dict[str, float | None]:
            raise AssertionError  # the executor path computes the metrics itself

        def load(self, path: Path) -> object:
            return {"wx": 1.2, "wy": -0.8}

        def dependencies(self) -> dict[str, str]:
            return {}

    return LogisticAdapter()


def make_store(root: Path) -> Any:
    return Store(root)


class Store:
    """Resolves one explicit version and hands the adapter an empty directory (the model is a constant)."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def resolve(self, name: str, model: str, *, alias: str | None = None, version: int | None = None) -> ResolvedModel:
        assert name == NAME and (alias or version)
        return ResolvedModel(name, model, 3, "run", (alias,) if alias else (), "active")

    def fetch(self, resolved: ResolvedModel, dest: Path) -> tuple[Path, ModelMetadata]:
        dest.mkdir(parents=True, exist_ok=True)
        features = (("x", "double"), ("y", "double"))
        meta = ModelMetadata("scored_v1", "plain", features, "bad", ("entity",), "snapshot_date", SPEC.config_hash())
        return dest, meta


class Collected:
    """Counts the rows every action brings back to the driver."""

    def __init__(self) -> None:
        self.largest = 0
        self.calls = 0

    def note(self, size: int) -> None:
        self.largest = max(self.largest, size)
        self.calls += 1


@pytest.fixture(scope="module")
def executor_scoring_spark() -> Iterator[Any]:
    pyspark = pytest.importorskip("pyspark")
    if not (Path(pyspark.__file__).parent / "jars").is_dir():
        pytest.skip("classic pyspark is not installed (run with uv run --isolated --with pyspark==4.0.1)")
    if shutil.which("java") is None:
        pytest.skip("java is not on PATH")
    os.environ["PYSPARK_PYTHON"] = sys.executable
    from pyspark.sql import SparkSession  # noqa: PLC0415  # pyright: ignore[reportMissingImports]

    session = (
        SparkSession.builder.master("local[2]")
        .appName("bricksmith-executor-scoring")
        .config("spark.ui.enabled", "false")
        .config("spark.sql.shuffle.partitions", "4")
        .getOrCreate()
    )
    session.sparkContext.setLogLevel("ERROR")
    yield session
    session.stop()


@pytest.fixture
def collected(monkeypatch: pytest.MonkeyPatch) -> Collected:
    from pyspark.sql.classic.dataframe import DataFrame  # noqa: PLC0415  # pyright: ignore[reportMissingImports]

    seen = Collected()
    for method in ("collect", "toPandas", "take", "head", "first", "tail"):
        original = getattr(DataFrame, method)

        def spy(self: Any, *args: Any, _original: Any = original, **kwargs: Any) -> Any:
            result = _original(self, *args, **kwargs)
            seen.note(len(result) if hasattr(result, "__len__") else 1)
            return result

        monkeypatch.setattr(DataFrame, method, spy)
    return seen


@pytest.fixture
def frame(executor_scoring_spark: Any) -> Any:
    return executor_scoring_spark.createDataFrame([tuple(r.values()) for r in synthetic()], SCHEMA).repartition(4)


class Ctx:
    """The slice of the running task context the model helpers use."""

    def __init__(self, executor_scoring_spark: Any) -> None:
        self.io = SimpleNamespace(spark=executor_scoring_spark)
        self.entry = SimpleNamespace(targets=[SimpleNamespace(physical=NAME)])
        self.execution = SimpleNamespace(parameters={})
        self.written: dict[str, Any] = {}

    def write(self, output: str, frame: Any) -> None:
        self.written[output] = frame


def reference(rows: list[dict[str, Any]], adapter: Any) -> tuple[list[int], list[float], list[int]]:
    out = adapter.predict({"wx": 1.2, "wy": -0.8}, (), rows)
    return [r["bad"] for r in rows], [o["score"] for o in out], [o["prediction"] for o in out]


def test_predict_frame_equals_the_row_path_without_collecting_the_population(
    executor_scoring_spark: Any, frame: Any, tmp_path: Path, collected: Collected
) -> None:
    adapter, store = make_adapter(), make_store(tmp_path)
    prediction = frame.select("entity", "snapshot_date", "feature_time", "x", "y")
    scored = predict_frame(store, adapter, SPEC, prediction, name=NAME, alias="champion")
    got = {r["entity"]: r for r in scored.orderBy("entity").collect()}
    collected_before_scoring = collected.largest
    assert collected_before_scoring >= POPULATION  # the assertion below only holds because the spy sees collects
    want = predict_rows(store, adapter, SPEC, synthetic(), name=NAME, alias="champion")  # type: ignore[arg-type]
    assert len(got) == POPULATION == len(want)
    for expected in want:
        row = got[expected["entity"]]
        assert abs(row["score"] - expected["score"]) <= TOLERANCE
        assert row["prediction"] == expected["prediction"]
        assert (row["model"], row["model_version"]) == ("scored_v1", 3)
    assert [f.name for f in scored.schema.fields] == [
        "entity", "snapshot_date", "score", "prediction", "model", "model_version",
    ]  # fmt: skip


def test_predict_task_writes_a_lazy_frame_and_collects_nothing(
    executor_scoring_spark: Any, frame: Any, tmp_path: Path, collected: Collected, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, task = Ctx(executor_scoring_spark), SimpleNamespace(declaration=None)
    from bricksmith.mlops import tasks  # noqa: PLC0415

    declared = tasks.ModelTask("scored_v1", "predict", "unused", adapter="plain", alias="champion")
    monkeypatch.setattr(tasks, "model_task", lambda _task: (declared, SPEC))
    monkeypatch.setattr(tasks, "_store", lambda _ctx, _clients: make_store(tmp_path))
    monkeypatch.setattr(tasks, "get_adapter", lambda _name: make_adapter())
    prediction = frame.select("entity", "snapshot_date", "feature_time", "x", "y")
    count = predict_task(ctx, task, prediction, output="scores")
    assert count == POPULATION
    assert collected.largest < POPULATION and collected.calls == 0  # nothing was brought back to the driver
    assert ctx.written["scores"].count() == POPULATION


def test_evaluate_frame_equals_the_row_reference_within_tolerance(
    executor_scoring_spark: Any, frame: Any, tmp_path: Path, collected: Collected
) -> None:
    adapter, store = make_adapter(), make_store(tmp_path)
    resolved, metrics, bands = evaluate_frame(
        store, adapter, SPEC, frame.filter("split = 'evaluation'"), name=NAME, version=3
    )
    assert resolved.version == 3
    assert collected.largest <= 20  # totals, one aggregate row and the ten bands only
    rows = [r for r in synthetic() if r["split"] == "evaluation"]
    labels, scores, predictions = reference(rows, adapter)
    want = row_metrics(labels, scores, predictions)
    assert set(metrics) == set(want) == {"accuracy", "auc", "ks", "log_loss", "positive_rate", "rows"}
    for key, value in want.items():
        assert value is not None and metrics[key] is not None
        assert abs(metrics[key] - value) <= TOLERANCE, key  # type: ignore[operator]
    want_bands = row_bands(labels, scores)
    assert [b["band"] for b in bands] == [b["band"] for b in want_bands]
    for got_band, want_band in zip(bands, want_bands, strict=True):
        assert (got_band["rows"], got_band["events"]) == (want_band["rows"], want_band["events"])
        assert abs(got_band["event_rate"] - want_band["event_rate"]) <= TOLERANCE
    assert sum(b["rows"] for b in bands) == len(rows)
    assert 0.0 < metrics["ks"] < 1.0  # type: ignore[operator]


def test_evaluate_task_writes_the_metric_and_band_tables(
    executor_scoring_spark: Any, frame: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from bricksmith.mlops import tasks  # noqa: PLC0415

    declared = tasks.ModelTask("scored_v1", "evaluate", "unused", adapter="plain", version=3)
    monkeypatch.setattr(tasks, "model_task", lambda _task: (declared, SPEC))
    monkeypatch.setattr(tasks, "_store", lambda _ctx, _clients: make_store(tmp_path))
    monkeypatch.setattr(tasks, "get_adapter", lambda _name: make_adapter())
    ctx = Ctx(executor_scoring_spark)
    metrics = evaluate_task(ctx, SimpleNamespace(), frame, output="metrics", bands_output="bands")
    assert "ks" in metrics
    table = {r["metric"]: r["value"] for r in ctx.written["metrics"].collect()}
    assert table["ks"] == pytest.approx(metrics["ks"])
    assert {r["model_version"] for r in ctx.written["metrics"].collect()} == {3}
    bands = ctx.written["bands"].collect()
    assert 1 < len(bands) <= 10 and sum(b["rows"] for b in bands) == sum(
        1 for r in synthetic() if r["split"] == "evaluation"
    )


def test_one_class_and_empty_inputs_are_undefined_not_invented(executor_scoring_spark: Any) -> None:
    schema = "label int, score double, prediction int"
    one = executor_scoring_spark.createDataFrame([(1, 0.9, 1), (1, 0.4, 0)], schema)
    got = spark_metrics(one)
    assert got["auc"] is None and got["ks"] is None and got["rows"] == 2.0
    assert got == pytest.approx(row_metrics([1, 1], [0.9, 0.4], [1, 0]))
    empty = executor_scoring_spark.createDataFrame([], schema)
    assert spark_metrics(empty) == row_metrics([], [], [])
    assert spark_bands(empty) == []
    assert row_bands([1, 0], [1.0, 0.0])[-1]["band"] == 9  # a score of exactly 1.0 lands in the last band


def test_a_missing_feature_column_fails_before_any_batch_runs(
    executor_scoring_spark: Any, frame: Any, tmp_path: Path
) -> None:
    with pytest.raises(FeatureContractError, match="missing y"):
        predict_frame(make_store(tmp_path), make_adapter(), SPEC, frame.drop("y"), name=NAME, alias="champion")
