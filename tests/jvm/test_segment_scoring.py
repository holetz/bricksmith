"""Segmented predict and evaluate on Spark: each node keeps its segment's rows; a pass-through segment scores nothing.

Runs on a classic local Spark session: ``uv run --isolated --with pyspark==4.0.1 pytest tests/jvm -q``.
"""
# ruff: noqa: ANN401, ARG001, ARG002, PT018 - Spark frames are untyped; the store fixture patches the helpers

from __future__ import annotations

import os
import shutil
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.mlops import tasks
from bricksmith.mlops.meta import ModelMetadata
from bricksmith.mlops.spec import parse_spec
from bricksmith.mlops.store import ResolvedModel

if TYPE_CHECKING:
    from collections.abc import Iterator

SPEC = parse_spec(
    {
        "model": "split_v1",
        "columns": {"key": ["entity"]},
        "segments": [
            {"name": "north", "where": {"column": "region", "op": "eq", "value": "n"}},
            {"name": "trial", "where": {"column": "region", "op": "eq", "value": "t"}, "passthrough": True},
        ],
        "features": [{"name": "x", "type": "double"}],
        "label": {"name": "bad", "type": "int", "maturity_days": 0},
    }
)
SCHEMA = "entity bigint, snapshot_date date, feature_time date, segment string, x double, bad int, split string"
SCOPE = "main.sandbox"


def rows() -> list[tuple[Any, ...]]:
    """Six north rows (x 0..5, bad when x >= 3) and four trial rows; every row is in the evaluation split."""
    day = date(2026, 3, 31)
    north = [(i, day, day, "north", float(i), int(i >= 3), "evaluation") for i in range(6)]
    trial = [(10 + i, day, day, "trial", float(i), 0, "evaluation") for i in range(4)]
    return north + trial


def make_adapter() -> Any:
    """A pure-Python cut-off adapter defined inside a function, so it travels to the executors by value."""

    class CutAdapter:
        name = "cut"

        def predict(self, model: Any, features: Any, rows: Any) -> list[dict[str, Any]]:
            return [{"score": float(r["x"] >= 3), "prediction": int(r["x"] >= 3)} for r in rows]

        def load(self, path: Path) -> object:
            return {}

        def dependencies(self) -> dict[str, str]:
            return {}

    return CutAdapter()


class Store:
    """Resolves only the north segment's registered name; a pass-through segment must never reach it."""

    def __init__(self) -> None:
        self.names: list[str] = []

    def resolve(self, name: str, model: str, *, alias: str | None = None, version: int | None = None) -> ResolvedModel:
        self.names.append(name)
        assert name == f"{SCOPE}.split_v1__north" and version == 2
        return ResolvedModel(name, model, 2, "run", (), "active")

    def fetch(self, resolved: ResolvedModel, dest: Path) -> tuple[Path, ModelMetadata]:
        dest.mkdir(parents=True, exist_ok=True)
        meta = ModelMetadata("split_v1", "cut", (("x", "double"),), "bad", ("entity",), "snapshot_date", "")
        return dest, meta


class Ctx:
    """The slice of the running task context the model helpers use, for one segment's node."""

    def __init__(self, segment_scoring_spark: Any, segment: str) -> None:
        self.io = SimpleNamespace(spark=segment_scoring_spark)
        self.variant = {"segment": segment}
        self.entry = SimpleNamespace(targets=[SimpleNamespace(physical=f"{SCOPE}.scores_{segment}")])
        self.execution = SimpleNamespace(parameters={})
        self.written: dict[str, Any] = {}

    def write(self, output: str, frame: Any) -> None:
        self.written[output] = frame


@pytest.fixture(scope="module")
def segment_scoring_spark() -> Iterator[Any]:
    pyspark = pytest.importorskip("pyspark")
    if not (Path(pyspark.__file__).parent / "jars").is_dir():
        pytest.skip("classic pyspark is not installed (run with uv run --isolated --with pyspark==4.0.1)")
    if shutil.which("java") is None:
        pytest.skip("java is not on PATH")
    os.environ["PYSPARK_PYTHON"] = sys.executable
    from pyspark.sql import SparkSession  # noqa: PLC0415  # pyright: ignore[reportMissingImports]

    session = (
        SparkSession.builder.master("local[2]")
        .appName("bricksmith-segment-scoring")
        .config("spark.ui.enabled", "false")
        .config("spark.sql.shuffle.partitions", "2")
        .getOrCreate()
    )
    session.sparkContext.setLogLevel("ERROR")
    yield session
    session.stop()


@pytest.fixture
def segment_scoring_store(monkeypatch: pytest.MonkeyPatch) -> Store:
    found = Store()
    monkeypatch.setattr(tasks, "_store", lambda *_: found)
    monkeypatch.setattr(tasks, "get_adapter", lambda _: make_adapter())
    return found


def declare(monkeypatch: pytest.MonkeyPatch, role: str) -> None:
    declared = tasks.ModelTask("split_v1", role, "unused", adapter="cut", version=2, segmented=True)
    monkeypatch.setattr(tasks, "model_task", lambda _task: (declared, SPEC))


def test_segmented_predict_scores_only_its_segment(
    segment_scoring_spark: Any, segment_scoring_store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    declare(monkeypatch, "predict")
    frame = segment_scoring_spark.createDataFrame(rows(), SCHEMA)
    ctx = Ctx(segment_scoring_spark, "north")
    assert tasks.predict_task(ctx, SimpleNamespace(), frame, output="scores_{segment}") == 6
    written = ctx.written["scores_north"].collect()
    assert sorted(r["entity"] for r in written) == list(range(6))
    assert {(r["entity"], r["prediction"]) for r in written} == {(i, int(i >= 3)) for i in range(6)}
    assert {r["model_version"] for r in written} == {2}


def test_a_passthrough_segment_writes_null_scores_with_the_prediction_schema(
    segment_scoring_spark: Any, segment_scoring_store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    declare(monkeypatch, "predict")
    ctx = Ctx(segment_scoring_spark, "trial")
    assert (
        tasks.predict_task(
            ctx, SimpleNamespace(), segment_scoring_spark.createDataFrame(rows(), SCHEMA), output="scores_{segment}"
        )
        == 4
    )
    written = ctx.written["scores_trial"]
    assert written.columns == ["entity", "snapshot_date", "score", "prediction", "model", "model_version"]
    types = dict(written.dtypes)
    assert (types["score"], types["prediction"], types["model_version"]) == ("double", "int", "int")
    collected = written.collect()
    assert sorted(r["entity"] for r in collected) == [10, 11, 12, 13]
    assert {(r["score"], r["prediction"], r["model"], r["model_version"]) for r in collected} == {
        (None, None, "split_v1", None)
    }
    assert segment_scoring_store.names == []  # no model was resolved for a pass-through segment


def test_segmented_evaluate_measures_only_its_segment(
    segment_scoring_spark: Any, segment_scoring_store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    declare(monkeypatch, "evaluate")
    ctx = Ctx(segment_scoring_spark, "north")
    metrics = tasks.evaluate_task(
        ctx, SimpleNamespace(), segment_scoring_spark.createDataFrame(rows(), SCHEMA), output="m_{segment}"
    )
    assert metrics["rows"] == 6 and metrics["accuracy"] == 1.0
    assert {r["model_version"] for r in ctx.written["m_north"].collect()} == {2}
