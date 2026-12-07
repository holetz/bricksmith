"""Fidelity rules over synthetic dashboards and sheets."""

from __future__ import annotations

import pytest

from bricksmith.dashboards import Counter, Dashboard, Dataset, Filter, Page, Place, Text
from bricksmith.errors import ConfigError
from bricksmith.fidelity import built_elements, check_sheet, parse_sheet


def _dashboard(*widgets: object) -> Dashboard:
    items = tuple(Place(widget, 0, index * 2, 2, 2) for index, widget in enumerate(widgets))  # type: ignore[arg-type]
    return Dashboard(datasets=(Dataset(name="d", sql="SELECT 1", columns=("t",)),), pages=(Page("p", "P", items),))


def _sheet(*pairs: tuple[str, str]) -> object:
    return parse_sheet({"version": 1, "dashboard": "b.py", "element": [{"requested": r, "built": b} for r, b in pairs]})


COUNTER = Counter(dataset="d", column="t", title="Revenue")


def test_elements_map_by_title_name_and_text() -> None:
    board = _dashboard(COUNTER, Text(lines=("Notes", "more")), Filter(dataset="d", column="t"))
    assert built_elements([board]) == ("p/Revenue", "p/Notes", "p/d.t")


def test_complete_one_to_one_map_passes() -> None:
    report = check_sheet(_sheet(("Total revenue", "p/Revenue")), built_elements([_dashboard(COUNTER)]))  # type: ignore[arg-type]
    assert report.ok
    assert report.verdict == "passed"


def test_unmapped_request_fails() -> None:
    report = check_sheet(_sheet(("Total revenue", "")), built_elements([_dashboard(COUNTER)]))  # type: ignore[arg-type]
    assert {f.rule for f in report.findings} == {"fidelity.unmapped", "fidelity.unrequested"}


def test_unrequested_built_element_fails() -> None:
    report = check_sheet(_sheet(), built_elements([_dashboard(COUNTER)]))  # type: ignore[arg-type]
    assert [f.rule for f in report.findings] == ["fidelity.unrequested"]


def test_unknown_built_id_fails() -> None:
    report = check_sheet(_sheet(("Total revenue", "p/Missing")), built_elements([_dashboard(COUNTER)]))  # type: ignore[arg-type]
    assert "fidelity.unknown_built" in {f.rule for f in report.findings}


def test_duplicate_request_and_shared_built_fail() -> None:
    built = built_elements([_dashboard(COUNTER)])
    twice = check_sheet(_sheet(("A", "p/Revenue"), ("A", "p/Revenue")), built)  # type: ignore[arg-type]
    assert [f.rule for f in twice.findings] == ["fidelity.duplicate_requested"]
    shared = check_sheet(_sheet(("A", "p/Revenue"), ("B", "p/Revenue")), built)  # type: ignore[arg-type]
    assert [f.rule for f in shared.findings] == ["fidelity.shared_built"]


def test_repeated_built_id_is_a_load_error() -> None:
    with pytest.raises(ConfigError):
        built_elements([_dashboard(COUNTER, COUNTER)])


@pytest.mark.parametrize(
    "data",
    [
        [],
        {"version": 2, "dashboard": "b.py"},
        {"version": 1},
        {"version": 1, "dashboard": "b.py", "extra": 1},
        {"version": 1, "dashboard": "b.py", "element": [{"requested": ""}]},
        {"version": 1, "dashboard": "b.py", "element": [{"requested": "a", "oops": 1}]},
    ],
)
def test_invalid_sheet_is_a_configuration_error(data: object) -> None:
    with pytest.raises(ConfigError):
        parse_sheet(data)
