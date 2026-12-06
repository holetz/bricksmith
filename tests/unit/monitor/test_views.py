"""Views a sibling task may be reading are not replaced, and statements that meet one mid-replacement are retried."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from bricksmith.monitor import views
from bricksmith.monitor.stability.hook import create_serving, create_views, resolve
from bricksmith.monitor.stability.tables import SCHEMAS, view_statements
from bricksmith.monitor.views import ATTEMPTS, PROPERTY, execute_statement, fingerprint

SCOPE = "main.sales"
MISSING = "[TABLE_OR_VIEW_NOT_FOUND] The table or view main.sales.stability_actions_latest cannot be found"


class _Catalog:
    """A session that keeps view properties, like the catalog the tasks of a scope share."""

    def __init__(self, failures: int = 0, fail_on: str = "", message: str = MISSING) -> None:
        self.properties: dict[str, str] = {}
        self.writes: list[str] = []
        self.missing_reads: list[str] = []
        self.catalog = SimpleNamespace(tableExists=lambda name: name in self.properties)
        self.failures = failures
        self.fail_on = fail_on
        self.message = message

    def sql(self, statement: str) -> SimpleNamespace:
        words = statement.split()
        if words[0] == "SHOW":
            name = words[-1]
            if name not in self.properties:
                self.missing_reads.append(name)
                raise RuntimeError(MISSING)
            rows = [{"key": PROPERTY, "value": self.properties[name]}]
            return SimpleNamespace(collect=lambda: rows)
        name = words[4]
        if self.failures and self.fail_on in name:
            self.failures -= 1
            raise RuntimeError(self.message)
        self.writes.append(name)
        if words[3] == "VIEW":
            self.properties[name] = statement.split(f"'{PROPERTY}' = '", 1)[1].split("'", 1)[0]
        return SimpleNamespace(collect=list)


@pytest.fixture(autouse=True)
def pauses(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    slept: list[float] = []
    monkeypatch.setattr(views.time, "sleep", slept.append)
    return slept


def _declaration(**extra: object):  # noqa: ANN202 - a stability declaration
    return resolve({"period": "month", **extra}, {"orders": f"{SCOPE}.orders"})[0]


def test_a_second_task_of_the_scope_replaces_no_view() -> None:
    spark = _Catalog()
    declaration = _declaration(views=True, serving=True)
    assert create_views(spark, declaration) == []
    assert len(spark.writes) == len(view_statements(SCOPE))
    assert spark.missing_reads == []
    spark.writes.clear()
    assert create_views(spark, declaration) == []
    assert create_serving(spark, declaration, "run-2") == []
    assert all("serving_" in name for name in spark.writes)


def test_a_changed_schema_replaces_the_view() -> None:
    spark = _Catalog()
    statement = view_statements(SCOPE)[0]
    execute_statement(spark, statement, SCHEMAS)
    execute_statement(spark, statement, {**SCHEMAS, "extra": {"added": "STRING"}})
    assert len(spark.writes) == 2
    assert fingerprint(statement, SCHEMAS) != fingerprint(statement, {})


@pytest.mark.parametrize("target", ["stability_false_positive_rate", "stability_serving_alerts"])
def test_a_statement_that_meets_an_absent_view_is_retried(target: str, pauses: list[float]) -> None:
    spark = _Catalog(failures=1, fail_on=target)
    assert create_serving(spark, _declaration(serving=True), "run-1") == []
    assert f"{SCOPE}.{target}" in spark.writes
    assert pauses == [1.0]


def test_a_view_that_stays_absent_is_reported_after_the_last_attempt(pauses: list[float]) -> None:
    spark = _Catalog(failures=ATTEMPTS, fail_on="stability_false_positive_rate")
    errors = create_views(spark, _declaration(views=True))
    assert len(errors) == 1
    assert "TABLE_OR_VIEW_NOT_FOUND" in errors[0]
    assert len(pauses) == ATTEMPTS - 1


def test_another_error_is_not_retried(pauses: list[float]) -> None:
    spark = _Catalog(failures=1, fail_on="stability_latest", message="no privilege")
    assert len(create_views(spark, _declaration(views=True))) == 1
    assert pauses == []
