"""Numbers contract: loading, pinned evaluation, three-state verdicts, evidence and the gate."""

# ruff: noqa: PT018 - dense assertions in synthetic tests

from __future__ import annotations

import datetime as dt
import decimal
import json
import re
from typing import TYPE_CHECKING

import pytest

from bricksmith.quality import (
    GatePolicy,
    NumbersEvidence,
    QualityError,
    build_regression_report,
    evaluate_contract,
    load_numbers_contract,
    store_evidence,
)
from bricksmith.quality.numbers import SparkNumbersSource

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

CONTRACT = """
name = "shop panel"

[[measure]]
name = "revenue"
periods = ["2026-01", "2026-02"]
tolerance = { absolute = 0.5 }

[measure.published]
tables = { panel = "main.serve.revenue_panel" }
query = "SELECT period, total AS value FROM {panel} WHERE period IN ({periods})"

[measure.check]
tables = { sales = "main.raw.sales" }
query = "SELECT period, sum(amount) AS value FROM {sales} WHERE period IN ({periods}) GROUP BY period"
"""

PUBLISHED_SQL = (
    "SELECT period, total AS value FROM `main`.`serve`.`revenue_panel` VERSION AS OF 7 "
    "WHERE period IN ('2026-01', '2026-02')"
)
CHECK_SQL = (
    "SELECT period, sum(amount) AS value FROM `main`.`raw`.`sales` VERSION AS OF 12 "
    "WHERE period IN ('2026-01', '2026-02') GROUP BY period"
)


class FakeSource:
    """Versions per table and rows per pinned table, recording every query it ran."""

    def __init__(
        self,
        versions: Mapping[str, int | None],
        rows: Mapping[str, Sequence[Mapping[str, object]]],
        *,
        fail: str = "",
    ) -> None:
        self.versions = dict(versions)
        self.data = dict(rows)
        self.fail = fail
        self.queries: list[str] = []

    def version(self, table: str) -> int | None:
        return self.versions.get(table)

    def rows(self, sql: str) -> Sequence[Mapping[str, object]]:
        self.queries.append(sql)
        if self.fail and self.fail in sql:
            msg = "table version no longer retained"
            raise RuntimeError(msg)
        table = re.search(r"`(\w+)` VERSION AS OF", sql)
        assert table is not None
        return self.data[table.group(1)]


def _source(
    published: Sequence[Mapping[str, object]], check: Sequence[Mapping[str, object]], **kw: object
) -> FakeSource:
    versions = {"main.serve.revenue_panel": 7, "main.raw.sales": 12}
    return FakeSource(versions, {"revenue_panel": published, "sales": check}, **kw)  # type: ignore[arg-type]


GOOD = [{"period": "2026-01", "value": 100.0}, {"period": "2026-02", "value": 250.0}]


def test_measures_within_tolerance_pass_and_queries_read_pinned_versions() -> None:
    source = _source(GOOD, [{"period": "2026-01", "value": 100.4}, {"period": "2026-02", "value": 250}])
    evidence = evaluate_contract(source, load_numbers_contract(CONTRACT))
    (measure,) = evidence.measures
    assert source.queries == [PUBLISHED_SQL, CHECK_SQL]
    assert measure.status == "passed" and evidence.passed
    assert measure.pins == {"published": {"main.serve.revenue_panel": 7}, "check": {"main.raw.sales": 12}}
    assert [p.period for p in measure.periods] == ["2026-01", "2026-02"]
    assert measure.periods[0].allowed == 0.5


def test_a_measure_outside_tolerance_fails_and_the_evidence_names_the_versions() -> None:
    source = _source(GOOD, [{"period": "2026-01", "value": 101.0}, {"period": "2026-02", "value": 250.0}])
    evidence = evaluate_contract(source, load_numbers_contract(CONTRACT))
    (measure,) = evidence.measures
    assert measure.status == "failed"
    assert "2026-01" in measure.reason and "2026-02" not in measure.reason
    body = evidence.to_dict()
    assert body["measures"][0]["pins"] == {  # type: ignore[index]
        "check": {"main.raw.sales": 12},
        "published": {"main.serve.revenue_panel": 7},
    }
    assert "main.serve.revenue_panel@v7" in evidence.to_text() and "main.raw.sales@v12" in evidence.to_text()
    report = build_regression_report("numbers", checks=evidence.to_check_results())
    assert report.verdict == "fail" and report.exit_code == 4


def test_relative_tolerance_uses_the_larger_value() -> None:
    contract = load_numbers_contract(CONTRACT.replace("{ absolute = 0.5 }", "{ relative = 0.01 }"))
    source = _source(GOOD, [{"period": "2026-01", "value": 101}, {"period": "2026-02", "value": 252.6}])
    (measure,) = evaluate_contract(source, contract).measures
    assert [p.within for p in measure.periods] == [True, False]


@pytest.mark.parametrize(
    ("check", "words"),
    [
        ([{"period": "2026-01", "value": 100.0}], "2026-02: no check value"),
        ([*GOOD, {"period": "2026-02", "value": 250.0}], "2026-02: 2 check values"),
        ([{"period": "2026-01", "value": None}, GOOD[1]], "2026-01: a value is null"),
    ],
)
def test_missing_duplicate_or_null_periods_fail(check: list[dict[str, object]], words: str) -> None:
    (measure,) = evaluate_contract(_source(GOOD, check), load_numbers_contract(CONTRACT)).measures
    assert measure.status == "failed" and words in measure.reason


def test_undeclared_periods_are_ignored_and_engine_types_are_read() -> None:
    published = [{"period": dt.date(2026, 1, 1), "value": decimal.Decimal("10.25")}]
    check = [{"period": "2026-01-01", "value": 10.25}, {"period": "2025-12-01", "value": 1}]
    contract = load_numbers_contract(CONTRACT.replace('["2026-01", "2026-02"]', '["2026-01-01"]'))
    (measure,) = evaluate_contract(_source(published, check), contract).measures
    assert measure.status == "passed" and measure.periods[0].published == 10.25


def test_an_unpinnable_table_or_failing_query_is_not_verified() -> None:
    contract = load_numbers_contract(CONTRACT)
    view = FakeSource({"main.serve.revenue_panel": None, "main.raw.sales": 3}, {})
    (measure,) = evaluate_contract(view, contract).measures
    assert measure.status == "unavailable" and "main.serve.revenue_panel" in measure.reason
    assert view.queries == [] and not evaluate_contract(view, contract).passed
    (failed,) = evaluate_contract(_source(GOOD, GOOD, fail="sales"), contract).measures
    assert failed.status == "unavailable" and "check query failed" in failed.reason
    results = evaluate_contract(view, contract).to_check_results()
    assert build_regression_report("n", checks=results).verdict == "fail"
    lenient = build_regression_report("n", checks=results, policy=GatePolicy(allow_unavailable=True))
    assert lenient.verdict == "pass" and lenient.checks[0].status == "unavailable"


def test_evidence_is_stable_versioned_and_tamper_evident(tmp_path: Path) -> None:
    contract = load_numbers_contract(CONTRACT)
    first = evaluate_contract(_source(GOOD, GOOD), contract)
    second = evaluate_contract(_source(GOOD, GOOD), contract)
    assert first.to_json() == second.to_json() and first.to_dict()["version"] == 1
    assert NumbersEvidence.from_dict(json.loads(first.to_json())) == first
    path = store_evidence(first, tmp_path)
    assert path == tmp_path / "shop_panel" / f"{first.fingerprint}.json"
    assert store_evidence(second, tmp_path) == path
    tampered = json.loads(path.read_text(encoding="utf-8"))
    tampered["measures"][0]["status"] = "failed"
    with pytest.raises(QualityError, match="fingerprint"):
        NumbersEvidence.from_dict(tampered)
    with pytest.raises(QualityError, match="version"):
        NumbersEvidence.from_dict({**tampered, "version": 9})


def test_json_contracts_load_like_toml() -> None:
    toml = load_numbers_contract(CONTRACT)
    as_json = json.dumps({"name": toml.name, "measures": [m.to_dict() for m in toml.measures]})
    assert load_numbers_contract(as_json, fmt="json") == toml


@pytest.mark.parametrize(
    ("change", "words"),
    [
        (("{panel} WHERE", "{other} WHERE"), "unknown placeholder"),
        (('tables = { panel = "main.serve.revenue_panel" }', 'tables = { panel = "revenue_panel" }'), "catalog"),
        (('["2026-01", "2026-02"]', "[]"), "at least one period"),
        (('["2026-01", "2026-02"]', '["2026-01", "2026-01"]'), "repeats a period"),
        (("{ absolute = 0.5 }", "{ absolute = -1 }"), "tolerance"),
        (("{ absolute = 0.5 }", "{ exact = 1 }"), "tolerance"),
        (('name = "revenue"', 'name = "revenue"\ncolor = "red"'), "unknown field"),
        (("[measure.check]", "[measure.audit]"), "check side"),
        (("FROM {sales} WHERE", "FROM main.raw.sales WHERE"), "never uses"),
    ],
)
def test_bad_contracts_are_refused_offline(change: tuple[str, str], words: str) -> None:
    with pytest.raises(QualityError, match=words):
        load_numbers_contract(CONTRACT.replace(*change))


def test_contract_level_refusals() -> None:
    with pytest.raises(QualityError, match="declares no measure"):
        load_numbers_contract('name = "empty"')
    twice = CONTRACT + CONTRACT.split('name = "shop panel"', 1)[1]
    with pytest.raises(QualityError, match="repeats measure"):
        load_numbers_contract(twice)
    with pytest.raises(QualityError, match="contract name"):
        load_numbers_contract("[[measure]]\nname = 'x'")


def test_a_query_without_period_and_value_columns_makes_that_measure_unavailable() -> None:
    evidence = evaluate_contract(_source([{"month": "2026-01", "v": 1}], GOOD), load_numbers_contract(CONTRACT))
    (measure,) = evidence.measures
    assert measure.status == "unavailable" and "'period' and 'value'" in measure.reason


def test_a_bad_result_shape_leaves_the_other_measures_running() -> None:
    other = CONTRACT.split('name = "shop panel"', 1)[1].replace('name = "revenue"', 'name = "orders"')
    contract = load_numbers_contract(CONTRACT + other.replace("revenue_panel", "order_panel"))
    versions = {"main.serve.revenue_panel": 7, "main.raw.sales": 12, "main.serve.order_panel": 3}
    rows = {"revenue_panel": [{"month": "x"}], "order_panel": GOOD, "sales": GOOD}
    evidence = evaluate_contract(FakeSource(versions, rows), contract)  # type: ignore[arg-type]
    assert [m.status for m in evidence.measures] == ["unavailable", "passed"]


def test_the_tolerance_boundary_is_exact_for_decimals() -> None:
    contract = load_numbers_contract(CONTRACT.replace("{ absolute = 0.5 }", "{ absolute = 0.01 }"))
    dec = decimal.Decimal
    on_edge = _source(
        [{"period": "2026-01", "value": dec("1.01")}, GOOD[1]], [{"period": "2026-01", "value": dec("1.00")}, GOOD[1]]
    )
    (measure,) = evaluate_contract(on_edge, contract).measures
    assert measure.status == "passed"
    over = _source(
        [{"period": "2026-01", "value": dec("1.02")}, GOOD[1]], [{"period": "2026-01", "value": dec("1.00")}, GOOD[1]]
    )
    (measure,) = evaluate_contract(over, contract).measures
    assert measure.status == "failed"


class _Row(dict):  # type: ignore[type-arg]
    def asDict(self) -> dict[str, object]:  # noqa: N802 - Spark's name
        return dict(self)


class _Frame:
    def __init__(self, rows: list[_Row]) -> None:
        self._rows = rows

    def collect(self) -> list[_Row]:
        return self._rows


class _History:
    def __init__(self, version: int) -> None:
        self.version = version

    def collect(self) -> list[dict[str, int]]:
        return [{"version": self.version}]


class _Catalog:
    def tableExists(self, name: str) -> bool:  # noqa: N802 - Spark's name
        return name != "main.serve.missing"


class _Spark:
    catalog = _Catalog()

    def sql(self, text: str) -> object:
        if text.startswith("DESCRIBE HISTORY"):
            return _History(5)
        return _Frame([_Row(period="2026-01", value=1.0)])


def test_spark_source_reads_versions_and_rows() -> None:
    source = SparkNumbersSource(_Spark())
    assert source.version("main.raw.sales") == 5
    assert source.version("main.serve.missing") is None
    assert source.rows("SELECT 1") == [{"period": "2026-01", "value": 1.0}]
