"""The availability probe over fake runners: the three states, the reason and the per-runner cache."""

from __future__ import annotations

from typing import Any

import pytest

from bricksmith.billing import tables
from bricksmith.billing.probe import AVAILABLE, UNAVAILABLE, UNKNOWN, probe

_PROBE = "SELECT 1 FROM " + tables.USAGE + " LIMIT 0"  # noqa: S608


class Fake:
    """A runner that records its statements and raises ``error`` when one is given."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.seen: list[str] = []

    def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401, ARG002
        self.seen.append(statement)
        if self.error is not None:
            raise self.error
        return []


def test_a_succeeding_statement_is_available_and_reads_no_rows() -> None:
    runner = Fake()
    answer = probe(runner, tables.USAGE)
    assert (answer.state, answer.reason) == (AVAILABLE, "")
    assert runner.seen == [_PROBE]


@pytest.mark.parametrize(
    "message",
    [
        "[TABLE_OR_VIEW_NOT_FOUND] The table or view `system`.`billing`.`cost` cannot be found.",
        "[SCHEMA_NOT_FOUND] The schema `system`.`billing` cannot be found.",
        "table system.billing.cost does not exist",
    ],
)
def test_an_error_naming_a_missing_table_or_schema_is_unavailable(message: str) -> None:
    answer = probe(Fake(RuntimeError(message)), tables.COST)
    assert answer.state == UNAVAILABLE
    assert message in answer.reason


@pytest.mark.parametrize(
    "message",
    ["[INSUFFICIENT_PERMISSIONS] User does not have SELECT on table", "PERMISSION_DENIED: nope", "connection reset"],
)
def test_a_permission_refusal_or_any_other_error_is_unknown_with_the_reason(message: str) -> None:
    answer = probe(Fake(RuntimeError(message)), tables.ATTRIBUTED_COST)
    assert answer.state == UNKNOWN
    assert message in answer.reason


def test_a_refusal_that_also_says_does_not_exist_stays_unknown() -> None:
    answer = probe(Fake(RuntimeError("PERMISSION_DENIED: table may not exist or you lack access")), tables.USAGE)
    assert answer.state == UNKNOWN


def test_the_answer_is_cached_per_runner_and_table() -> None:
    first, second = Fake(), Fake()
    probe(first, tables.USAGE)
    probe(first, tables.USAGE)
    probe(first, tables.COST)
    probe(second, tables.USAGE)
    assert len(first.seen) == 2
    assert len(second.seen) == 1


def test_a_callable_runner_is_accepted() -> None:
    seen: list[str] = []

    def sql(text: str) -> list[dict[str, Any]]:
        seen.append(text)
        return []

    assert probe(sql, tables.USAGE).state == AVAILABLE
    assert seen == [_PROBE]
