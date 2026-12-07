"""The publication gate: verdict per staged table from checks, the stability light and the numbers contract."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.quality.errors import QualityError
from bricksmith.quality.publication_gate import (
    HELD,
    NOT_VERIFIED,
    PUBLISHABLE,
    GateReport,
    Light,
    evaluate_gate,
    light_from_rows,
    load_gate_declaration,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

ORDERS = "core.sales.orders"
ORDERS_STAGED = "core.sales_staging.orders"
LINES = "core.sales.lines"
LINES_STAGED = "core.sales_staging.lines"

NUMBERS = """
name = "kpis"

[[measure]]
name = "orders"
periods = ["2026-03"]

[measure.published]
tables = { panel = "core.sales_staging.orders" }
query = "SELECT period, n AS value FROM {panel} WHERE period IN ({periods})"

[measure.check]
tables = { src = "core.raw.orders" }
query = "SELECT period, count(*) AS value FROM {src} WHERE period IN ({periods}) GROUP BY period"
"""

DECLARATION = """
name = "sales"

[[gate]]
name = "orders"
tables = ["core.sales.orders"]
stability = "yellow"
numbers = "numbers.toml"

[[gate.check]]
kind = "nullability"
columns = ["id"]
"""


class FakeSource:
    """Rows and lights by staged name, numbers by query text; names missing from the maps cannot be read."""

    def __init__(
        self, data: Mapping[str, Any], lights: Mapping[str, Light], *, published: float = 5, check: float = 5
    ) -> None:
        self._data = dict(data)
        self._lights = dict(lights)
        self.values = {"orders": check, "n": published}
        self.published, self.check = published, check

    def data(self, table: str) -> Any:  # noqa: ANN401
        return self._data.get(table)

    def light(self, dataset: str) -> Light:
        return self._lights[dataset]

    def version(self, table: str) -> int | None:
        return {"core.sales_staging.orders": 3, "core.raw.orders": 8}.get(table)

    def rows(self, sql: str) -> Sequence[Mapping[str, object]]:
        return [{"period": "2026-03", "value": self.published if "sales_staging" in sql else self.check}]


GOOD = [{"id": 1}, {"id": 2}]
BAD = [{"id": 1}, {"id": None}]


def _declaration(tmp_path: Path, text: str = DECLARATION) -> Any:  # noqa: ANN401
    (tmp_path / "numbers.toml").write_text(NUMBERS, encoding="utf-8")
    return load_gate_declaration(text, base=tmp_path)


def _run(tmp_path: Path, source: FakeSource, *, allow: bool = False, extra: bool = False) -> GateReport:
    outputs = {ORDERS: ORDERS_STAGED} | ({LINES: LINES_STAGED} if extra else {})
    return evaluate_gate(_declaration(tmp_path), outputs, source, source, allow_unverified=allow)


def test_everything_passing_is_publishable(tmp_path: Path) -> None:
    report = _run(tmp_path, FakeSource({ORDERS_STAGED: GOOD}, {ORDERS_STAGED: Light("yellow", "2026-03")}))
    assert report.verdict == PUBLISHABLE
    assert report.exit_code == 0
    assert [v.status for v in report.verdicts] == ["passed"]
    numbers = next(i for i in report.verdicts[0].items if i.kind == "numbers")
    assert numbers.observed["pins"] == {
        "check": {"core.raw.orders": 8},
        "published": {"core.sales_staging.orders": 3},
    }
    assert set(report.numbers) == {"orders"}


def test_a_failing_check_holds_the_gate(tmp_path: Path) -> None:
    report = _run(tmp_path, FakeSource({ORDERS_STAGED: BAD}, {ORDERS_STAGED: Light("green", "2026-03")}))
    assert report.verdict == HELD
    assert report.exit_code == 4
    assert report.failed == (ORDERS,)
    assert "HELD" in report.to_text()
    assert "nullability" in report.to_text() or "not_null" in report.to_text()


def test_an_unreadable_table_is_not_verified_and_holds_unless_allowed(tmp_path: Path) -> None:
    source = FakeSource({}, {ORDERS_STAGED: Light("green", "2026-03")})
    held = _run(tmp_path, source)
    assert held.verdicts[0].status == NOT_VERIFIED
    assert held.verdict == HELD
    allowed = _run(tmp_path, source, allow=True)
    assert allowed.verdict == PUBLISHABLE
    assert allowed.not_verified == (ORDERS,)  # still reported as not verified


def test_a_missing_column_is_not_verified_never_passed(tmp_path: Path) -> None:
    report = _run(tmp_path, FakeSource({ORDERS_STAGED: [{"other": 1}]}, {ORDERS_STAGED: Light("green", "p")}))
    check = next(i for i in report.verdicts[0].items if i.kind == "check")
    assert check.status == NOT_VERIFIED
    assert report.verdict == HELD


def test_the_light_levels(tmp_path: Path) -> None:
    def judge(light: Light | None, allowed: str = "yellow") -> str:
        text = DECLARATION.replace('"yellow"', f'"{allowed}"')
        lights = {} if light is None else {ORDERS_STAGED: light}
        source = FakeSource({ORDERS_STAGED: GOOD}, lights)
        _declaration(tmp_path)  # writes numbers.toml
        declaration = load_gate_declaration(text, base=tmp_path)
        return evaluate_gate(declaration, {ORDERS: ORDERS_STAGED}, source, source).verdicts[0].status

    assert judge(Light("green", "p")) == "passed"
    assert judge(Light("yellow", "p")) == "passed"
    assert judge(Light("yellow", "p"), "green") == "failed"
    assert judge(Light("red", "p")) == "failed"
    assert judge(Light(None, reason="no results")) == NOT_VERIFIED
    assert judge(None) == NOT_VERIFIED  # the source raised: not read


def test_light_from_rows_judges_the_latest_period_and_skips_accepted() -> None:
    rows = [
        {"period": "2026-01", "status": "red"},
        {"period": "2026-02", "status": "green"},
        {"period": "2026-02", "status": "yellow"},
        {"period": "2026-02", "status": "red", "mark": "accepted"},
    ]
    assert light_from_rows(rows) == Light("yellow", "2026-02")
    assert light_from_rows([]).status is None
    assert light_from_rows([{"period": "p", "status": "red", "mark": "accepted"}]).status is None
    assert light_from_rows([{"period": "p", "status": "purple"}]).status is None


def test_a_failing_numbers_measure_fails_and_an_unpinned_one_is_not_verified(tmp_path: Path) -> None:
    lights = {ORDERS_STAGED: Light("green", "p")}
    failing = _run(tmp_path, FakeSource({ORDERS_STAGED: GOOD}, lights, published=6, check=5))
    assert failing.verdicts[0].status == "failed"
    source = FakeSource({ORDERS_STAGED: GOOD}, lights)
    source.version = lambda _t: None  # type: ignore[method-assign]
    unpinned = _run(tmp_path, source)
    assert unpinned.verdicts[0].status == NOT_VERIFIED
    assert unpinned.verdict == HELD


def test_an_undeclared_output_is_not_verified(tmp_path: Path) -> None:
    source = FakeSource({ORDERS_STAGED: GOOD}, {ORDERS_STAGED: Light("green", "p")})
    report = _run(tmp_path, source, extra=True)
    by_table = {v.table: v for v in report.verdicts}
    assert by_table[ORDERS].status == "passed"
    assert by_table[LINES].status == NOT_VERIFIED
    assert by_table[LINES].items[0].reason == "no gate declared for this output"
    assert report.verdict == HELD


def test_with_no_gate_declared_every_output_is_not_verified() -> None:
    declaration = load_gate_declaration('name = "empty"\n')
    source = FakeSource({}, {})
    report = evaluate_gate(declaration, {ORDERS: ORDERS_STAGED, LINES: LINES_STAGED}, source)
    assert {v.status for v in report.verdicts} == {NOT_VERIFIED}
    assert report.verdict == HELD


def test_a_group_gives_one_verdict_per_table() -> None:
    text = """
name = "sales"
[[gate]]
name = "pair"
tables = ["core.sales.orders", "core.sales.lines"]
[[gate.check]]
kind = "nullability"
columns = ["id"]
"""
    declaration = load_gate_declaration(text)
    source = FakeSource({ORDERS_STAGED: GOOD, LINES_STAGED: BAD}, {})
    report = evaluate_gate(declaration, {ORDERS: ORDERS_STAGED, LINES: LINES_STAGED}, source)
    assert {v.table: v.status for v in report.verdicts} == {ORDERS: "passed", LINES: "failed"}
    assert report.verdict == HELD


def test_the_report_round_trips_and_rejects_tampering(tmp_path: Path) -> None:
    report = _run(tmp_path, FakeSource({ORDERS_STAGED: GOOD}, {ORDERS_STAGED: Light("green", "p")}))
    data = report.to_dict()
    assert GateReport.from_dict(data) == report
    assert GateReport.from_dict(data).fingerprint == report.fingerprint
    tampered = {**data, "verdict": "publishable", "name": "other"}
    with pytest.raises(QualityError, match="fingerprint"):
        GateReport.from_dict(tampered)
    with pytest.raises(QualityError, match="version"):
        GateReport.from_dict({**data, "version": 9})


def test_a_declared_table_the_run_does_not_output_is_refused(tmp_path: Path) -> None:
    source = FakeSource({}, {})
    with pytest.raises(QualityError, match="does not output"):
        evaluate_gate(_declaration(tmp_path), {LINES: LINES_STAGED}, source)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('name = "x"\n[[gate]]\nname = "g"\ntables = []\nstability = "green"\n', "non-empty tables"),
        ('name = "x"\n[[gate]]\nname = "g"\ntables = ["a.b.c"]\n', "no check, stability or numbers"),
        ('name = "x"\n[[gate]]\nname = "g"\ntables = ["a.b"]\nstability = "green"\n', "catalog.schema.table"),
        ('name = "x"\n[[gate]]\nname = "g"\ntables = ["a.b.c"]\nstability = "red"\n', "red never passes"),
        (
            'name = "x"\n[[gate]]\nname = "g"\ntables = ["a.b.c"]\nstability = "green"\nbogus = 1\n',
            "unknown gate field",
        ),
        ('name = "x"\n[[gate]]\nname = "g"\ntables = ["a.b.c"]\nnumbers = "missing.toml"\n', "cannot read numbers"),
        (
            (
                'name = "x"\n[[gate]]\nname = "g"\ntables = ["a.b.c"]\nstability = "green"\n'
                '[[gate]]\nname = "h"\ntables = ["a.b.c"]\nstability = "green"\n'
            ),
            "declared by gates",
        ),
        ("name = [", "not valid TOML"),
    ],
)
def test_declaration_mistakes_are_refused_offline(text: str, message: str) -> None:
    with pytest.raises(QualityError, match=message):
        load_gate_declaration(text)
