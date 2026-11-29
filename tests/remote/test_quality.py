"""Quality on the selected workspace: Spark comparison, checks, and check tasks / write conditions in the runner."""
# ruff: noqa: PT018 - dense assertions and synthetic SQL in remote tests

from __future__ import annotations

import dataclasses
import datetime as dt
import decimal
import json
import textwrap
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.graph import load_graph
from bricksmith.plan import build_plan
from bricksmith.quality import (
    Check,
    GatePolicy,
    QualityError,
    Tolerance,
    build_regression_report,
    compare,
    compare_rows,
    condition_sql,
    plan_for_frames,
    run_check,
)
from bricksmith.runner import apply_plan
from bricksmith.storage import SparkTableIO, WriteCheckError, current_version
from bricksmith.storage.sql import quote

if TYPE_CHECKING:
    from pathlib import Path

    from bricksmith.clients import Clients
    from bricksmith.context import ExecutionContext

DDL = "id INT, name STRING, score DOUBLE"
LEFT = [(1, "a", 1.0), (2, "b", 2.0), (3, "c", None), (4, None, 4.0)]
RIGHT = [(1, "a", 1.0), (2, "B", 2.5), (3, "c", None), (5, "e", 5.0)]


class Env:
    """Spark session and naming for one test-owned schema."""

    def __init__(self, spark: Any, schema: str, catalog: str) -> None:  # noqa: ANN401
        self.spark, self.schema, self.catalog = spark, schema, catalog

    def name(self, table: str) -> str:
        return f"{self.catalog}.{self.schema}.{table}"

    def table(self, table: str, rows: list[tuple[Any, ...]], ddl: str = DDL) -> Any:  # noqa: ANN401
        self.spark.createDataFrame(rows, ddl).write.mode("overwrite").saveAsTable(self.name(table))
        return self.spark.table(self.name(table))


@pytest.fixture
def quality_env(remote_context: ExecutionContext, remote_clients: Clients, test_schema: str) -> Env:
    return Env(remote_clients.spark(), test_schema, remote_context.catalog or "")


def counts(report: Any) -> tuple[Any, ...]:  # noqa: ANN401
    return (
        report.status,
        report.missing_in_right,
        report.extra_in_right,
        report.matched_keys,
        report.rows_with_differences,
        {c.name: c.mismatches for c in report.columns},
    )


def test_comparison_counts_tolerances_and_samples_match_hand_values(quality_env: Env) -> None:
    left, right = quality_env.table("l", LEFT), quality_env.table("r", RIGHT)
    plan = plan_for_frames(left, right, ["id"], left_name="l", right_name="r")
    assert plan.executable and [c.name for c in plan.columns] == ["name", "score"]
    report = compare(left, right, plan)
    assert counts(report) == (
        "different",
        1,
        1,
        3,
        1,
        {"name": 1, "score": 1},
    )  # hand-derived: id 4 missing, 5 extra, id 2 changed
    assert report.samples == {} and (report.left.rows, report.right.rows) == (4, 4)  # type: ignore[union-attr]
    # The pure reference and Spark agree on the same plan (both are complete reports).
    names = ["id", "name", "score"]
    rows_l: list[dict[str, object]] = [dict(zip(names, r, strict=True)) for r in LEFT]
    rows_r: list[dict[str, object]] = [dict(zip(names, r, strict=True)) for r in RIGHT]
    assert compare_rows(rows_l, rows_r, plan).to_dict() == report.to_dict()
    # Tolerance exactly at the boundary matches (2.0 vs 2.5, absolute 0.5); a smaller one does not.
    at = plan_for_frames(left, right, ["id"], tolerances={"score": Tolerance(absolute=0.5)})
    assert {c.name: c.mismatches for c in compare(left, right, at).columns}["score"] == 0
    beyond = plan_for_frames(left, right, ["id"], tolerances={"score": Tolerance(absolute=0.25)})
    assert {c.name: c.mismatches for c in compare(left, right, beyond).columns}["score"] == 1
    ints = quality_env.table("i1", [(1, 3)], "id INT, v INT"), quality_env.table("i2", [(1, 4)], "id INT, v INT")
    rel = plan_for_frames(ints[0], ints[1], ["id"], tolerances={"v": Tolerance(relative=0.25)})  # allowed 0.25 * 4 = 1
    assert compare(*ints, rel).rows_with_differences == 0
    over = plan_for_frames(ints[0], ints[1], ["id"], tolerances={"v": Tolerance(relative=0.2)})  # allowed 0.8 < 1
    assert compare(*ints, over).rows_with_differences == 1
    # Samples are bounded and only present when requested.
    many_l = quality_env.table("ml", [(i, "x", 0.0) for i in range(1, 6)])
    many_r = quality_env.table("mr", [(i, "y", 0.0) for i in range(1, 6)] + [(8, "z", 0.0), (9, "z", 0.0)])
    plan2 = plan_for_frames(many_l, many_r, ["id"])
    full = compare(many_l, many_r, plan2, sample_limit=2)
    assert full.columns[0].mismatches == 5 and full.extra_in_right == 2
    assert len(full.samples["mismatch:name"]) == 2 and len(full.samples["extra_in_right"]) == 2
    assert full.samples["mismatch:name"][0] == {"key": {"id": 1}, "left": "x", "right": "y"}
    assert compare(many_l, many_r, plan2, sample_limit=1).samples["extra_in_right"] == [{"id": 8}]
    assert compare(many_l, many_r, plan2).samples == {}
    # Identical and empty datasets.
    assert compare(left, left, plan).status == "identical"
    empty = quality_env.table("e1", [], DDL), quality_env.table("e2", [], DDL)
    assert counts(compare(*empty, plan)) == ("identical", 0, 0, 0, 0, {"name": 0, "score": 0})
    assert compare(left, empty[0], plan).missing_in_right == 4


def test_duplicate_null_keys_and_unsupported_types(quality_env: Env) -> None:
    left = quality_env.table("l", [(1, "a", 1.0), (1, "a", 1.0), (2, "b", 2.0)])
    right = quality_env.table("r", [(1, "a", 1.0), (2, "b", 2.0), (None, "n", 0.0)])
    plan = plan_for_frames(left, right, ["id"])
    report = compare(left, right, plan)
    assert report.status == "invalid" and report.matched_keys == 0 and report.columns == ()
    assert (report.left.duplicate_key_groups, report.left.duplicate_key_rows, report.left.null_key_rows) == (1, 2, 0)  # type: ignore[union-attr]
    assert report.right.null_key_rows == 1 and report.right.duplicate_key_groups == 0  # type: ignore[union-attr]
    assert (
        build_regression_report("dup", comparisons={"t": report}, policy=GatePolicy(max_differing_rows=99)).verdict
        == "fail"
    )
    typed_l = quality_env.spark.sql("SELECT 1 AS id, map('a', 1) AS m, X'0A' AS b, 'x' AS s, array(1, 2) AS arr")
    typed_r = quality_env.spark.sql("SELECT 1 AS id, map('a', 1) AS m, X'0A' AS b, 'y' AS s, array(1, 2) AS arr")
    auto = plan_for_frames(typed_l, typed_r, ["id"])
    assert [c.name for c in auto.columns] == ["arr", "s"]
    assert {(d.code, d.column, d.severity) for d in auto.diagnostics} == {
        ("unsupported_type", "m", "warning"),
        ("unsupported_type", "b", "warning"),
    }
    done = compare(typed_l, typed_r, auto)
    assert {c.name: c.mismatches for c in done.columns} == {"arr": 0, "s": 1}
    blocked = plan_for_frames(typed_l, typed_r, ["id"], columns=["s", "m"])
    assert not blocked.executable and compare(typed_l, typed_r, blocked).status == "invalid"


def test_every_check_kind_on_spark(quality_env: Env) -> None:
    rows = [
        (1, "a", dt.datetime(2026, 1, 1, tzinfo=dt.UTC), 1),
        (2, "b", dt.datetime(2025, 12, 31, tzinfo=dt.UTC), None),
        (3, "z", None, None),
    ]
    data = quality_env.table("d", rows, "id INT, kind STRING, seen TIMESTAMP, opt INT")
    now = dt.datetime(2026, 1, 2, tzinfo=dt.UTC)
    assert run_check(Check.grain("id"), data).status == "passed"
    dup = quality_env.table("dup", [(1, "a"), (1, "b"), (None, "c")], "id INT, kind STRING")
    result = run_check(Check.grain("id"), dup, sample_limit=3)
    assert result.status == "failed" and result.observed == {
        "duplicate_groups": 1,
        "duplicate_rows": 2,
        "null_key_rows": 1,
        "rows": 3,
    }
    assert result.samples == ({"id": None}, {"id": 1}) and run_check(Check.grain("id"), dup).samples == ()
    other = quality_env.table("o", [(1,), (2,), (2,)], "id INT")
    assert run_check(Check.cardinality("id", expect="one_to_many"), data, other).status == "passed"
    assert run_check(Check.cardinality("id"), data, other).status == "failed"
    miss = run_check(Check.cardinality("id", expect="one_to_many", require_match=True), data, other, sample_limit=2)
    assert miss.status == "failed" and miss.observed["unmatched_rows"] == 1 and miss.samples == ({"id": 3},)
    failed = run_check(Check.not_null("opt", "id"), data)
    assert failed.status == "failed" and failed.observed["nulls"] == {"opt": 2, "id": 0}
    accepted = run_check(Check.accepted_values("kind", ["a", "b"]), data, sample_limit=3)
    assert accepted.status == "failed" and accepted.observed["invalid_rows"] == 1 and accepted.samples == ("z",)
    assert run_check(Check.accepted_values("opt", [1]), data).observed["invalid_rows"] == 2
    assert run_check(Check.accepted_values("opt", [1], allow_null=True), data).status == "passed"
    assert run_check(Check.completeness("opt"), data).status == "failed"
    assert run_check(Check.completeness("opt", min_ratio=1 / 3), data).status == "passed"
    day = 86400.0
    assert run_check(Check.freshness("seen", max_age_seconds=day), data, now=now).status == "passed"
    assert run_check(Check.freshness("seen", max_age_seconds=day - 1), data, now=now).status == "failed"
    assert run_check(Check.freshness("kind", max_age_seconds=1), data, now=now).status == "unavailable"
    empty = quality_env.table("e", [], "id INT, seen TIMESTAMP")
    assert run_check(Check.completeness("id"), empty).status == "unavailable"
    assert run_check(Check.freshness("seen", max_age_seconds=1), empty, now=now).status == "unavailable"
    assert run_check(Check.grain("nope"), data).status == "unavailable"


def test_spark_matches_row_engine_on_null_semantics_precision_and_samples(quality_env: Env) -> None:
    ddl = "v INT, seen TIMESTAMP, d DATE"
    ts = dt.datetime(2026, 1, 1, 12, 0, 0, 900000, tzinfo=dt.UTC)
    day = dt.date(2026, 1, 2)
    raw = [(1, ts, day), (None, ts, day), (2, ts, day)]
    frame = quality_env.table("par", raw, ddl)
    rows = [{"v": v, "seen": s, "d": d} for v, s, d in raw]
    now = dt.datetime(2026, 1, 1, 12, 0, 1, tzinfo=dt.UTC)
    day_now = dt.datetime(2026, 1, 2, 12, 0, tzinfo=dt.UTC)
    cases: list[tuple[Check, dt.datetime | None]] = [
        (Check.accepted_values("v", [1, None], allow_null=True), None),
        (Check.accepted_values("v", [1, 2], allow_null=True), None),
        (Check.accepted_values("v", [1, 2]), None),
        (Check.freshness("seen", max_age_seconds=0.2), now),
        (Check.freshness("seen", max_age_seconds=0.1), now),
        (Check.freshness("seen", max_age_seconds=0.09), now),
        (Check.freshness("d", max_age_seconds=12 * 3600), day_now),
        (Check.freshness("d", max_age_seconds=12 * 3600 - 1), day_now),
    ]
    for check, at in cases:
        spark = run_check(check, frame, sample_limit=5, now=at)
        local = run_check(check, rows, sample_limit=5, now=at)
        assert (spark.status, spark.observed.get("invalid_rows"), spark.samples) == (
            local.status,
            local.observed.get("invalid_rows"),
            local.samples,
        ), check.name
    empty = quality_env.table("par_e", [], ddl)
    allnull = quality_env.table("par_n", [(1, None, None)], ddl)
    for target in (empty, allnull):
        assert run_check(Check.freshness("seen", max_age_seconds=1), target, now=now).status == "unavailable"
    keys = [(1, "x"), (1, "x"), (None, "y"), (2, None), (2, None), (None, None)]
    kframe = quality_env.table("par_k", keys, "a INT, b STRING")
    krows = [{"a": a, "b": b} for a, b in keys]
    for limit in (None, 2, 10):
        spark = run_check(Check.grain("a", "b"), kframe, sample_limit=limit)
        local = run_check(Check.grain("a", "b"), krows, sample_limit=limit)
        assert (spark.status, dict(spark.observed), spark.samples) == (
            local.status,
            dict(local.observed),
            local.samples,
        )
    nullonly = quality_env.table("par_o", [(1,), (None,), (None,)], "a INT")
    assert run_check(Check.grain("a"), nullonly, sample_limit=3).samples == ({"a": None},)


def test_spark_numeric_severity_matches_row_engine(quality_env: Env) -> None:
    ddl = "a INT, b INT, amt DECIMAL(30,4), x DOUBLE, s STRING"
    big = decimal.Decimal("123456789012345678901234.5678")
    nan, inf = float("nan"), float("inf")
    left = [
        (1, 1, big, 0.0, "k"),
        (1, 2, decimal.Decimal("10.5000"), 0.0, "k"),
        (2, 1, None, 1.0, "k"),
        (2, 2, None, 0.0, "k"),
    ]
    right = [
        (1, 1, decimal.Decimal("0.0001"), -2.0, "k"),
        (1, 2, decimal.Decimal("10.5001"), 2.0, "k"),
        (2, 1, decimal.Decimal("1.0000"), nan, "z"),
        (2, 2, None, inf, "k"),
    ]
    lf, rf = quality_env.table("sv_l", left, ddl), quality_env.table("sv_r", right, ddl)
    plan = plan_for_frames(lf, rf, ["a", "b"])
    names = ["a", "b", "amt", "x", "s"]
    rows_l = [dict(zip(names, r, strict=True)) for r in left]
    rows_r = [dict(zip(names, r, strict=True)) for r in right]
    for limit in (None, 2, 10):
        spark = compare(lf, rf, plan, sample_limit=limit, numeric_severity=True)
        local = compare_rows(rows_l, rows_r, plan, sample_limit=limit, numeric_severity=True)
        assert spark.to_dict() == local.to_dict(), limit
    full = compare(lf, rf, plan, sample_limit=10, numeric_severity=True)
    assert {c.name: c.max_abs_deviation for c in full.columns}["amt"] == "123456789012345678901234.5677"
    assert "numeric_severity" not in compare(lf, rf, plan, sample_limit=2).to_dict()


def test_spark_wide_decimal_severity_matches_row_engine_and_raises_by_value(quality_env: Env) -> None:
    ddl = "a INT, amt DECIMAL(38,2), whole DECIMAL(38,0)"
    huge = decimal.Decimal("9" * 36 + ".99")
    below, negative = decimal.Decimal("9" * 36 + ".98"), decimal.Decimal("-" + "9" * 36 + ".99")
    left = [(1, decimal.Decimal("1.00"), decimal.Decimal(1)), (2, huge, decimal.Decimal("9" * 38)), (3, None, None)]
    right = [
        (1, decimal.Decimal("2.50"), decimal.Decimal(2)),
        (2, below, decimal.Decimal("9" * 37)),
        (3, None, None),
    ]
    lf, rf = quality_env.table("wd_l", left, ddl), quality_env.table("wd_r", right, ddl)
    plan = plan_for_frames(lf, rf, ["a"])
    names = ["a", "amt", "whole"]
    rows_l = [dict(zip(names, r, strict=True)) for r in left]
    rows_r = [dict(zip(names, r, strict=True)) for r in right]
    for limit in (None, 5):
        spark = compare(lf, rf, plan, sample_limit=limit, numeric_severity=True)
        local = compare_rows(rows_l, rows_r, plan, sample_limit=limit, numeric_severity=True)
        assert spark.to_dict() == local.to_dict(), limit
    assert {c.name: c.max_abs_deviation for c in spark.columns}["amt"] == "1.5"
    over_l = quality_env.table("wd_ol", [(1, huge, decimal.Decimal(0))], ddl)
    over_r = quality_env.table("wd_or", [(1, negative, decimal.Decimal(1))], ddl)
    over_plan = plan_for_frames(over_l, over_r, ["a"])
    with pytest.raises(QualityError, match="'amt'"):
        compare(over_l, over_r, over_plan, numeric_severity=True)
    with pytest.raises(QualityError, match="'amt'"):
        compare_rows(
            [{"a": 1, "amt": huge, "whole": 0}],
            [{"a": 1, "amt": negative, "whole": 1}],
            over_plan,
            numeric_severity=True,
        )


@pytest.mark.parametrize("scale", [35, 36, 37, 38])
def test_spark_deep_scale_decimal_severity_matches_row_engine(quality_env: Env, scale: int) -> None:
    ddl = f"a INT, v DECIMAL(38,{scale})"
    exact = decimal.Context(prec=80)
    unit = exact.scaleb(decimal.Decimal(1), -scale)
    top = decimal.Decimal("9" * (38 - scale) + "." + "9" * scale)

    def dec(text: str, plus: int = 0) -> decimal.Decimal:
        return exact.add(decimal.Decimal(text), exact.multiply(unit, plus))

    left = [
        (1, dec("0.5")),
        (2, dec("0.5", 1)),
        (3, exact.minus(top)),
        (4, top),
        (5, dec("-0.25")),
        (6, dec("0.75", 1)),
    ]
    right = [
        (1, dec("-0.5", 1)),
        (2, dec("0.5", -1)),
        (3, exact.subtract(unit, top)),
        (4, exact.subtract(top, unit)),
        (5, dec("0.25")),
        (6, dec("0.25")),
    ]
    lf, rf = quality_env.table(f"ds{scale}_l", left, ddl), quality_env.table(f"ds{scale}_r", right, ddl)
    plan = plan_for_frames(lf, rf, ["a"])
    rows_l = [{"a": a, "v": v} for a, v in left]
    rows_r = [{"a": a, "v": v} for a, v in right]
    for limit in (None, 10):
        spark = compare(lf, rf, plan, sample_limit=limit, numeric_severity=True)
        local = compare_rows(rows_l, rows_r, plan, sample_limit=limit, numeric_severity=True)
        assert spark.to_dict() == local.to_dict(), limit
    overflow_l = quality_env.table(f"ds{scale}_ol", [(1, top)], ddl)
    overflow_r = quality_env.table(f"ds{scale}_or", [(1, exact.minus(top))], ddl)
    overflow_plan = plan_for_frames(overflow_l, overflow_r, ["a"])
    with pytest.raises(QualityError, match="'v'"):
        compare(overflow_l, overflow_r, overflow_plan, numeric_severity=True)
    with pytest.raises(QualityError, match="'v'"):
        compare_rows([{"a": 1, "v": top}], [{"a": 1, "v": exact.minus(top)}], overflow_plan, numeric_severity=True)


def _project(root: Path, files: dict[str, str]) -> None:
    for rel, body in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(body).lstrip(), encoding="utf-8")


def test_check_task_and_write_conditions_run_through_the_runner(
    quality_env: Env, remote_context: ExecutionContext, tmp_path: Path
) -> None:
    target = quote(quality_env.name("orders"))
    input_checks = [
        condition_sql(Check.not_null("id")),
        condition_sql(Check.accepted_values("kind", ["a", "b"])),
        condition_sql(Check.grain("id")),
    ]
    target_checks = [condition_sql(Check.grain("id"), relation=target)]
    files = {
        "bricksmith.toml": "",
        "catalogs/lg/stage/seed.py": f"""
            from bricksmith.tasks import OverwriteTable

            class Seed(OverwriteTable):
                outputs = "orders"
                schema = {{"id": "int", "kind": "string"}}
                input_checks = {json.dumps(input_checks)}
                target_checks = {json.dumps(target_checks)}

                def build(self, ctx):
                    return ctx.io.spark.createDataFrame([(1, "a"), (2, "b")], "id INT, kind STRING")
        """,
        "catalogs/lg/stage/check_orders.py": """
            from bricksmith.quality import Check, require_check
            from bricksmith.tasks import Task

            class CheckOrders(Task):
                def run(self, ctx):
                    require_check(Check.grain("id"), ctx.read("orders"))
                    require_check(Check.accepted_values("kind", ["a", "b"]), ctx.read("orders"))
        """,
    }
    _project(tmp_path, files)
    context = dataclasses.replace(
        remote_context, catalogs={"lg": quality_env.catalog}, schemas={"stage": quality_env.schema}
    )
    io = SparkTableIO(quality_env.spark)
    graph = load_graph(tmp_path, context=context)
    plan = build_plan(graph)
    assert not plan.errors
    report = apply_plan(plan, graph, project_root=tmp_path, execution=context, table_io=io)
    assert report.ok, report.to_json()
    assert sorted(report.ids("succeeded")) == ["lg.stage.check_orders", "lg.stage.seed"]
    version = current_version(quality_env.spark, quality_env.name("orders"))
    # A violating batch is refused by the write conditions before anything is committed.
    bad = [(1, "a"), (1, "b")]
    for rows, message in ((bad, "grain"), ([(1, "zzz")], "kind"), ([(None, "a")], "IS NOT NULL")):
        frame = quality_env.spark.createDataFrame(rows, "id INT, kind STRING")
        with pytest.raises(WriteCheckError, match="check failed"):
            io.write(
                quality_env.name("orders"),
                frame,
                operation="overwrite",
                options={"write": "overwrite", "input_checks": input_checks, "target_checks": target_checks},
            )
        assert current_version(quality_env.spark, quality_env.name("orders")) == version, message
    # A failing check task fails in the runner with the quality error code and gates the run.
    quality_env.spark.createDataFrame([(1, "a"), (1, "q")], "id INT, kind STRING").write.mode("overwrite").saveAsTable(
        quality_env.name("orders")
    )
    failing = apply_plan(
        build_plan(graph, roots=["lg.stage.check_orders"], upstream=False, partial=True),
        graph,
        project_root=tmp_path,
        execution=context,
        table_io=io,
    )
    assert not failing.ok
    result = next(r for r in failing.results if r.task_id == "lg.stage.check_orders")
    assert result.state == "failed" and result.error is not None and "check" in json.dumps(dict(result.error))
