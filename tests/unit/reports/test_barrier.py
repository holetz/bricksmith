"""The sensitive-column barrier and recorded decisions, on a synthetic registry."""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import pytest

from bricksmith.errors import ValidationError
from bricksmith.registry.model import parse_registry
from bricksmith.reports import (
    Chart,
    Column,
    Decision,
    Report,
    ReportRefused,
    Series,
    Table,
    check_report,
    load_decisions,
    parse_decisions,
    render_report,
)

if TYPE_CHECKING:
    from pathlib import Path

TABLE = "cat.sch.people"
REGISTRY = parse_registry(
    {
        "version": 1,
        "columns": [
            {"name": "city", "type": "string", "sensitivity": "public"},
            {"name": "salary", "type": "double", "sensitivity": "restricted"},
            {"name": "nickname", "type": "string"},
        ],
        "tables": {TABLE: {"columns": {"city": {}, "salary": {}, "nickname": {}}}},
    }
)
TODAY = dt.date(2026, 1, 10)


def _report(*sources: str) -> Report:
    columns = tuple(Column(name=src.split(".")[-1], sources=(src,)) for src in sources)
    return Report("R", (Table("T", columns, ((1,) * len(columns),)),))


def test_public_column_passes() -> None:
    refused, released = check_report(_report(f"{TABLE}.city"), REGISTRY, today=TODAY)
    assert (refused, released) == ((), ())


def test_sensitive_column_is_refused_without_a_decision() -> None:
    with pytest.raises(ReportRefused) as caught:
        render_report(_report(f"{TABLE}.salary"), REGISTRY, today=TODAY)
    assert [f.rule for f in caught.value.findings] == ["report.sensitive"]


def test_barrier_fails_closed() -> None:
    refused, _ = check_report(_report(f"{TABLE}.nickname", f"{TABLE}.missing", "bad"), REGISTRY, today=TODAY)
    assert [f.rule for f in refused] == ["report.unclassified", "report.unregistered", "report.unregistered"]


def test_unbound_column_is_refused() -> None:
    report = Report("R", (Table("T", (Column("computed"),), ()),))
    refused, _ = check_report(report, REGISTRY, today=TODAY)
    assert [f.rule for f in refused] == ["report.unbound"]


def test_chart_series_and_labels_are_checked() -> None:
    chart = Chart("C", "bar", ("a",), (Series("s", (1.0,), (f"{TABLE}.salary",)),), (f"{TABLE}.city",))
    refused, _ = check_report(Report("R", (chart,)), REGISTRY, today=TODAY)
    assert [f.subject for f in refused] == ["C / s"]


def test_recorded_decision_releases_and_is_listed() -> None:
    decision = Decision(f"{TABLE}.salary", "audit approved", "ana", "2026-02-01")
    page = render_report(_report(f"{TABLE}.salary"), REGISTRY, [decision], today=TODAY)
    assert "Recorded decisions" in page
    assert "audit approved" in page


def test_expired_decision_refuses_again() -> None:
    decision = Decision(f"{TABLE}.salary", "audit approved", "ana", "2026-01-09")
    refused, _ = check_report(_report(f"{TABLE}.salary"), REGISTRY, [decision], today=TODAY)
    assert "decision expired 2026-01-09" in refused[0].message


def test_decision_covers_only_its_source() -> None:
    decision = Decision(f"{TABLE}.city", "x", "ana", "2026-02-01")
    refused, _ = check_report(_report(f"{TABLE}.salary"), REGISTRY, [decision], today=TODAY)
    assert len(refused) == 1


def test_parse_decisions_validates(tmp_path: Path) -> None:
    good = {"decision": [{"source": "a.b.c.d", "reason": "r", "author": "a", "expires": "2026-02-01"}]}
    assert parse_decisions(good)[0].author == "a"
    for bad in (
        {"decision": [{"source": "a", "reason": "", "author": "a", "expires": "2026-02-01"}]},
        {"decision": [{"source": "a", "reason": "r", "author": "a", "expires": "soon"}]},
        {"decision": [{"source": "a", "reason": "r", "author": "a", "expires": "2026-02-01", "x": 1}]},
        {"other": []},
    ):
        with pytest.raises(ValidationError):
            parse_decisions(bad)
    path = tmp_path / "d.toml"
    path.write_text('[[decision]]\nsource = "a.b.c.d"\nreason = "r"\nauthor = "a"\nexpires = "2026-02-01"\n')
    assert load_decisions(path)[0].source == "a.b.c.d"
    with pytest.raises(ValidationError):
        load_decisions(tmp_path / "missing.toml")
