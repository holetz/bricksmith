from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from bricksmith.errors import ValidationError
from bricksmith.tasks import CostUsageTable
from bricksmith.tasks.cost_usage import KEYS, OPTION_KEY, SCHEMAS, CostSources, cost_options
from bricksmith.tasks.tables import check_frame, column_types

NOW = datetime(2026, 1, 2, tzinfo=UTC)


class FakeFrame:
    def __init__(self, data: list[tuple[Any, ...]], ddl: str) -> None:
        self.data = data
        self.dtypes = [(part.split()[0].strip("`"), part.split()[1].lower()) for part in ddl.split(", ")]

    def rows(self) -> list[dict[str, Any]]:
        names = [name for name, _ in self.dtypes]
        return [dict(zip(names, item, strict=True)) for item in self.data]


class FakeSpark:
    def createDataFrame(self, data: list[tuple[Any, ...]], ddl: str) -> FakeFrame:  # noqa: N802 - Spark's name
        return FakeFrame(data, ddl)


def option(options: Any) -> dict[str, Any]:  # noqa: ANN401 - a declaration's options
    return dict(options[OPTION_KEY])


def ctx(spark: object | None = None) -> Any:  # noqa: ANN401 - a fake
    target = SimpleNamespace(name="project_costs", physical="main.ops.project_costs")
    return SimpleNamespace(entry=SimpleNamespace(targets=(target,)), io=SimpleNamespace(spark=spark))


def test_the_kind_fixes_schema_keys_and_primary_key() -> None:
    class ProjectCosts(CostUsageTable):
        cost_usage = "usage_daily"
        cost_days = 35
        cost_tag_keys = ("project", "cost_center")
        cost_jobs = {"nightly": "11"}  # noqa: RUF012 - the declaration under test

    declaration = ProjectCosts.declaration
    assert declaration.kind == "cost_usage_table"
    assert column_types(declaration.options) == SCHEMAS["usage_daily"]
    assert declaration.options["keys"] == list(KEYS["usage_daily"])
    assert declaration.options["primary_key"] == list(KEYS["usage_daily"])
    chosen = option(declaration.options)
    assert chosen["tag_keys"] == ["project", "cost_center"]
    assert chosen["resources"]["jobs"] == {"11": "nightly"}


def test_the_wasted_kind_declares_its_own_keys() -> None:
    class Wasted(CostUsageTable):
        cost_usage = "wasted"

    assert Wasted.declaration.options["keys"] == list(KEYS["wasted"])
    assert option(Wasted.declaration.options)["days"] == 35


@pytest.mark.parametrize(
    ("attributes", "message"),
    [
        ({}, "cost_usage must be one of"),
        ({"cost_usage": "nope"}, "cost_usage must be one of"),
        ({"cost_usage": "wasted", "cost_days": 0}, "cost_days must be a positive integer"),
        ({"cost_usage": "wasted", "cost_tag_keys": ["bad key"]}, "malformed entries"),
        ({"cost_usage": "wasted", "cost_jobs": ["11"]}, "must map a declared key"),
        ({"cost_usage": "wasted", "cost_warehouses": {"w": "a b"}}, "malformed entry"),
    ],
)
def test_bad_options_are_refused(attributes: dict[str, object], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        cost_options(attributes)


def test_a_declaration_may_not_set_what_the_kind_derives() -> None:
    with pytest.raises(ValidationError, match="derives"):

        class Bad(CostUsageTable):
            cost_usage = "wasted"
            keys = ("usage_date",)


def test_the_task_builds_a_frame_matching_its_schema() -> None:
    seen: list[str] = []

    class ProjectCosts(CostUsageTable):
        cost_usage = "usage_daily"
        cost_tag_keys = ("project",)
        cost_jobs = {"nightly": "11"}  # noqa: RUF012 - the declaration under test

        def usage_sources(self, ctx: Any) -> CostSources:  # noqa: ANN401, ARG002 - the hook's contract
            def sql(text: str) -> list[dict[str, Any]]:
                seen.append(text)
                return [{"usage_date": date(2026, 1, 1), "job_id": "11", "quantity": 1, "list_cost": 2, "unpriced": 0,
                         "tag_0": None}]  # fmt: skip

            return CostSources(sql=sql, now=lambda: NOW)

    frame = ProjectCosts().build(ctx(FakeSpark()))
    check_frame("project_costs", column_types(ProjectCosts.declaration.options), frame)
    rows = frame.rows()  # type: ignore[attr-defined]
    assert [row["attribution"] for row in rows] == ["job:nightly"]
    assert "date_sub(current_date(), 35)" in seen[0]


def test_build_needs_spark_and_a_sql_source() -> None:
    class Wasted(CostUsageTable):
        cost_usage = "wasted"

        def usage_sources(self, ctx: Any) -> CostSources:  # noqa: ANN401, ARG002 - the hook's contract
            return CostSources(sql=lambda _t: [], now=lambda: NOW)

    with pytest.raises(ValidationError, match="through a Spark session"):
        Wasted().build(ctx(None))

    class NoSql(CostUsageTable):
        cost_usage = "wasted"

        def usage_sources(self, ctx: Any) -> CostSources:  # noqa: ANN401, ARG002 - the hook's contract
            return CostSources()

    with pytest.raises(ValidationError, match="CostSources with a SQL source"):
        NoSql().build(ctx(FakeSpark()))


def test_the_default_source_reads_rows_through_spark() -> None:
    class Wasted(CostUsageTable):
        cost_usage = "wasted"

    class Row:
        def asDict(self) -> dict[str, int]:  # noqa: N802 - Spark's name
            return {"a": 1}

    spark = SimpleNamespace(sql=lambda _text: SimpleNamespace(collect=lambda: [Row()]))
    sources = Wasted().usage_sources(ctx(spark))
    assert sources.sql is not None
    assert sources.sql("SELECT 1") == [{"a": 1}]
    with pytest.raises(ValidationError, match="needs a Spark session"):
        Wasted().usage_sources(ctx(None)).sql("SELECT 1")  # type: ignore[misc]
