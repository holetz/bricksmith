"""The offline Genie SQL and benchmark checks on synthetic bodies and declarations; no workspace."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.dab import genie_check as check
from bricksmith.dab.genie import Benchmark, GenieSpaceSpec
from bricksmith.dab.jobs import Findings
from bricksmith.errors import UsageError

if TYPE_CHECKING:
    from pathlib import Path


def body(*examples: str, benchmarks: tuple[str, ...] = ()) -> dict[str, Any]:
    return {
        "data_sources": {
            "tables": [{"identifier": "dev_main.sales.orders"}, {"identifier": "dev_main.sales.customers"}],
            "metric_views": [{"identifier": "dev_main.sales.revenue"}],
        },
        "instructions": {
            "example_question_sqls": [
                {"id": str(n), "question": [f"q{n}"], "sql": sql.splitlines(keepends=True)}
                for n, sql in enumerate(examples)
            ]
        },
        "benchmarks": {
            "questions": [
                {"id": f"b{n}", "question": [f"b{n}"], "answer": [{"format": "SQL", "content": [sql]}]}
                for n, sql in enumerate(benchmarks)
            ]
        },
    }


def codes(findings: Findings) -> list[tuple[str, str]]:
    return [(item.code, item.severity) for item in findings.items]


COLUMNS = {
    "dev_main.sales.orders": frozenset({"id", "customer_id", "amount"}),
    "dev_main.sales.customers": frozenset({"id", "name"}),
}


def test_a_clean_space_has_no_sql_finding() -> None:
    findings = Findings()
    sql = (
        "-- top customers\nWITH t AS (SELECT o.customer_id, SUM(o.amount) AS total FROM dev_main.sales.orders o "
        "GROUP BY o.customer_id)\nSELECT c.name, t.total FROM t JOIN `dev_main`.sales.customers AS c ON c.id = "
        "t.customer_id WHERE c.name <> 'a;b' ORDER BY t.total DESC;"
    )
    check.check_sql("sales", body(sql, benchmarks=("SELECT revenue FROM dev_main.sales.revenue",)), findings, COLUMNS)
    assert findings.items == []


def test_a_missing_column_is_an_error_with_the_snapshot() -> None:
    findings = Findings()
    sql = "SELECT o.amount, o.discount, orders.discount FROM dev_main.sales.orders o"
    check.check_sql("sales", body(sql), findings, COLUMNS)
    assert codes(findings) == [(check.UNKNOWN_COLUMN, "error")]
    assert "dev_main.sales.orders has no column 'discount'" in findings.items[0].message


def test_columns_are_not_checked_without_a_snapshot_or_for_unknown_tables() -> None:
    findings = Findings()
    check.check_sql("sales", body("SELECT r.anything FROM dev_main.sales.revenue r"), findings, COLUMNS)
    check.check_sql("sales", body("SELECT o.discount FROM dev_main.sales.orders o"), findings)
    assert findings.items == []


def test_a_table_that_is_not_a_source_is_an_error() -> None:
    findings = Findings()
    check.check_sql("sales", body("SELECT * FROM main.sales.orders JOIN dev_main.sales.orders USING (id)"), findings)
    assert codes(findings) == [(check.UNKNOWN_TABLE, "error")]
    assert "reads main.sales.orders" in findings.items[0].message


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ("SELECT 'open FROM dev_main.sales.orders", "unterminated"),
        ("SELECT (1 FROM dev_main.sales.orders", "never closed"),
        ("SELECT 1) FROM dev_main.sales.orders", "no opening"),
        ("SELECT 1; SELECT 2", "2 statements"),
        ("DELETE FROM dev_main.sales.orders", "not a query"),
        ("  -- only a comment\n", "empty"),
    ],
)
def test_a_statement_that_does_not_parse_is_an_error(sql: str, reason: str) -> None:
    findings = Findings()
    check.check_sql("sales", body(sql), findings)
    assert codes(findings) == [(check.PARSE, "error")]
    assert reason in findings.items[0].message


def test_sql_blocks_carry_the_first_default_of_each_parameter() -> None:
    rendered = body("SELECT * FROM dev_main.sales.orders WHERE id = :id AND region = :region")
    rendered["instructions"]["example_question_sqls"][0]["parameters"] = [
        {"name": "id", "type_hint": "INT", "default_value": {"values": ["7", "8"]}},
        {"name": "region", "type_hint": "STRING"},
    ]
    [block] = check.sql_blocks(rendered)
    assert block.where == "example 'q0'"
    assert block.parameters == (("id", "7"), ("region", None))


def spec(*benchmarks: Benchmark) -> GenieSpaceSpec:
    return GenieSpaceSpec(key="sales", title="Sales", warehouse_id="w", benchmarks=benchmarks)


def covered(questions: int, phrasings: int = 2) -> list[Benchmark]:
    return [
        Benchmark(f"question {q} phrasing {p}", f"SELECT {q} FROM dev_main.sales.orders")  # noqa: S608 - test data
        for q in range(questions)
        for p in range(phrasings)
    ]


def test_a_well_covered_benchmark_set_passes() -> None:
    findings = Findings()
    items = covered(5)
    items[1] = Benchmark(items[1].question, "select 0\n  FROM dev_main.sales.orders; -- same truth")
    check.lint_benchmarks(spec(*items), findings)
    assert findings.items == []


def test_a_benchmark_set_over_500_is_an_error() -> None:
    findings = Findings()
    check.lint_benchmarks(spec(*covered(167, 3)), findings)
    assert codes(findings) == [(check.BENCHMARK_LIMIT, "error")]
    assert "501 benchmark phrasings; the limit is 500" in findings.items[0].message


def test_few_questions_and_bad_phrasing_counts_are_warnings() -> None:
    findings = Findings()
    items = [*covered(2), Benchmark("lonely", "SELECT 99 FROM dev_main.sales.orders")]
    items += [Benchmark(f"many {n}", "SELECT 42 FROM dev_main.sales.orders") for n in range(5)]
    check.lint_benchmarks(spec(*items), findings)
    assert codes(findings) == [
        (check.BENCHMARK_FEW, "warning"),
        (check.BENCHMARK_PHRASINGS, "warning"),
        (check.BENCHMARK_PHRASINGS, "warning"),
    ]
    assert "4 distinct benchmark question(s)" in findings.items[0].message
    assert "'lonely' has 1 phrasing(s)" in findings.items[1].message
    assert "'many 0' has 5 phrasing(s)" in findings.items[2].message


def test_a_question_without_ground_truth_needs_manual_review() -> None:
    findings = Findings()
    items = [
        *covered(5),
        Benchmark("no truth", "  "),
        Benchmark("today", "SELECT COUNT(*) FROM dev_main.sales.orders WHERE day = current_date"),
        Benchmark("today again", "SELECT count(*) FROM dev_main.sales.orders WHERE day = CURRENT_DATE"),
        Benchmark("literal", "SELECT 'now' FROM dev_main.sales.orders"),
        Benchmark("literal again", "SELECT 'now' FROM dev_main.sales.orders"),
    ]
    check.lint_benchmarks(spec(*items), findings)
    assert codes(findings) == [(check.BENCHMARK_REVIEW, "warning")] * 3
    assert "'no truth' has no ground truth SQL" in findings.items[0].message
    assert "uses current_date" in findings.items[1].message


def test_read_columns_lowers_names_and_refuses_a_bad_shape(tmp_path: Path) -> None:
    good = tmp_path / "columns.json"
    good.write_text(json.dumps({"Dev_Main.Sales.Orders": ["ID", "amount"]}), encoding="utf-8")
    assert check.read_columns(good) == {"dev_main.sales.orders": frozenset({"id", "amount"})}
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"t": "id"}), encoding="utf-8")
    with pytest.raises(UsageError, match="must be a JSON object"):
        check.read_columns(bad)
    with pytest.raises(UsageError, match="cannot read"):
        check.read_columns(tmp_path / "missing.json")
