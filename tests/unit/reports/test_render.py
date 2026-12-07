"""The rendered file is self-contained, escaped and written only after the barrier passes."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest

from bricksmith.registry.model import parse_registry
from bricksmith.reports import Chart, Column, Report, ReportRefused, Series, Table, render_report, write_report

if TYPE_CHECKING:
    from pathlib import Path

SRC = "cat.sch.t.city"
REGISTRY = parse_registry(
    {
        "version": 1,
        "columns": [{"name": "city", "type": "string", "sensitivity": "public"}],
        "tables": {"cat.sch.t": {"columns": {"city": {}}}},
    }
)


def _report() -> Report:
    table = Table("Cities <b>", (Column("city", (SRC,)),), (("<script>alert(1)</script>",),))
    bar = Chart("Bars", "bar", ("a", "b"), (Series("n", (1.0, -2.0), (SRC,)),), (SRC,))
    line = Chart("Line", "line", ("a", "b"), (Series("n", (1.0, 3.0), (SRC,)), Series("m", (0.0, 1.0), (SRC,))), (SRC,))
    return Report("Title & more", (table, bar, line))


def test_output_is_self_contained_and_escaped() -> None:
    page = render_report(_report(), REGISTRY)
    assert "<script" not in page
    assert not re.search(r"(?:src|href)\s*=|url\(|@import|https?://", page)
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "<svg" in page
    assert "<polyline" in page
    assert page.count("<rect") == 2
    assert "Title &amp; more" in page


def test_empty_data_still_renders() -> None:
    chart = Chart("Empty", "line", (), (Series("n", (), (SRC,)),), (SRC,))
    assert "<svg" in render_report(Report("R", (chart,)), REGISTRY)


def test_write_report_creates_the_file(tmp_path: Path) -> None:
    target = write_report(tmp_path / "out" / "r.html", _report(), REGISTRY)
    assert target.read_text(encoding="utf-8").startswith("<!DOCTYPE html>")


def test_refused_report_leaves_no_file(tmp_path: Path) -> None:
    report = Report("R", (Table("T", (Column("x"),), ()),))
    with pytest.raises(ReportRefused):
        write_report(tmp_path / "r.html", report, REGISTRY)
    assert not (tmp_path / "r.html").exists()
