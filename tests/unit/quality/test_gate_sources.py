"""Gate sources: the stability light from a store and staged data through a Spark session (fakes)."""

from __future__ import annotations

from typing import Any

from bricksmith.monitor.stability.engine import MemoryStore
from bricksmith.quality.gate_sources import SparkGateSource, SparkResultsStore, StabilityStoreLights
from bricksmith.quality.publication_gate import Light


def _store() -> MemoryStore:
    rows = [
        {"dataset": "a.b.t", "period": "2026-01", "status": "red"},
        {"dataset": "a.b.t", "period": "2026-02", "status": "yellow"},
        {"dataset": "a.b.other", "period": "2026-02", "status": "red"},
    ]
    return MemoryStore({"results": rows})


def test_the_light_comes_from_the_dataset_results_of_the_store() -> None:
    lights = StabilityStoreLights(_store())
    assert lights.light("a.b.t") == Light("yellow", "2026-02")
    assert lights.light("a.b.missing").status is None


class FakeCatalog:
    def __init__(self, existing: set[str]) -> None:
        self.existing = existing

    def tableExists(self, name: str) -> bool:  # noqa: N802
        return name in self.existing


class FakeSpark:
    def __init__(self, existing: set[str]) -> None:
        self.catalog = FakeCatalog(existing)
        self.read: list[str] = []

    def table(self, name: str) -> Any:  # noqa: ANN401
        self.read.append(name)
        return f"frame:{name}"


def test_a_missing_staged_table_answers_none_and_an_existing_one_a_frame() -> None:
    spark = FakeSpark({"c.s_staging.t"})
    source = SparkGateSource(spark)
    assert source.data("c.s_staging.t") == "frame:c.s_staging.t"
    assert source.data("c.s_staging.gone") is None
    assert spark.read == ["c.s_staging.t"]


def test_without_a_stability_store_the_light_is_not_verified() -> None:
    light = SparkGateSource(FakeSpark(set())).light("c.s.t")
    assert light.status is None
    assert "no stability store" in light.reason


def test_a_source_with_lights_delegates_to_them() -> None:
    source = SparkGateSource(FakeSpark(set()), StabilityStoreLights(_store()))
    assert source.light("a.b.t").status == "yellow"


def test_the_spark_results_store_reads_only_the_results_kind() -> None:
    store = SparkResultsStore(FakeSpark(set()), "c.mon.results")
    assert store.rows("alerts", "a.b.t") == []


class FrameSpark(FakeSpark):
    def __init__(self) -> None:
        super().__init__(set())
        self.conditions: list[str] = []

    def table(self, name: str) -> Any:  # noqa: ANN401
        assert name == "c.mon.results"
        outer = self

        class Row:
            def asDict(self) -> dict[str, Any]:  # noqa: N802
                return {"period": "2026-02", "status": "green", "mark": ""}

        class Frame:
            def where(self, condition: str) -> Frame:
                outer.conditions.append(condition)
                return self

            def select(self, *_columns: str) -> Frame:
                return self

            def collect(self) -> list[Row]:
                return [Row()]

        return Frame()


def test_the_spark_results_store_filters_the_dataset_with_a_quoted_literal() -> None:
    spark = FrameSpark()
    store = SparkResultsStore(spark, "c.mon.results")
    assert store.rows("results", "a.b't") == [{"period": "2026-02", "status": "green", "mark": ""}]
    assert spark.conditions == ["dataset = 'a.b\\'t'"]
