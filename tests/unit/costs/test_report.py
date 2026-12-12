"""The cost report over synthetic rows: grouping, the window, currencies and the three outputs."""

from __future__ import annotations

import re
from datetime import date
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.costs import report
from bricksmith.costs.checks import unpriced_of
from bricksmith.errors import ValidationError

if TYPE_CHECKING:
    from pathlib import Path

AS_OF = date(2026, 12, 10)


def row(day: str, attribution: str, sku: str, cost: float | None, quantity: float, **extra: str) -> dict[str, Any]:
    return {
        "usage_date": day,
        "attribution": attribution,
        "sku_name": sku,
        "list_cost": cost,
        "quantity": quantity,
        "currency": extra.get("currency", "USD") if cost is not None else None,
    }


ROWS = [
    row("2026-12-09", "job:a", "JOBS", 30.0, 10.0),
    row("2026-12-09", "unattributed", "SQL", 10.0, 4.0),
    row("2026-12-08", "job:a", "JOBS", 60.0, 20.0),
    row("2026-12-08", "job:b", "JOBS", 0.0, 0.0),
    row("2026-11-01", "job:a", "JOBS", 999.0, 99.0),  # outside the 30-day window that starts 2026-11-11
    row("2026-12-08", "job:a", "NEW", None, 5.0),
    row("2026-12-08", "job:a", "JOBS", 7.0, 1.0, currency="EUR"),
]


def test_by_attribution_orders_by_cost_with_the_share_of_the_total() -> None:
    found = report.build(ROWS, as_of=AS_OF)
    assert [r["key"] for r in found["rows"]] == ["job:a", "unattributed", "job:b"]
    assert found["rows"][0] == {"key": "job:a", "list_cost": 90.0, "quantity": 36.0, "share": 0.9}
    assert found["total_list_cost"] == 100.0
    assert found["currency"] == "USD"
    assert (found["since"], found["window_days"]) == ("2026-11-11", 30)


def test_a_second_currency_and_unpriced_usage_are_reported_apart() -> None:
    found = report.build(ROWS, as_of=AS_OF)
    assert found["other_currencies"] == {"EUR": 7.0}
    assert found["unpriced_quantity"] == 5.0
    assert found["total_list_cost"] == 100.0  # neither the EUR row nor the unpriced one is added


def test_by_day_is_ordered_by_date_and_by_sku_groups_the_sku() -> None:
    assert [r["key"] for r in report.build(ROWS, as_of=AS_OF, by="day")["rows"]] == ["2026-12-08", "2026-12-09"]
    skus = {r["key"]: r["list_cost"] for r in report.build(ROWS, as_of=AS_OF, by="sku")["rows"]}
    assert skus == {"JOBS": 90.0, "SQL": 10.0, "NEW": 0.0}


def test_a_shorter_window_drops_the_older_days_and_an_unknown_grouping_is_refused() -> None:
    assert report.build(ROWS, as_of=AS_OF, window_days=2)["total_list_cost"] == 40.0  # only 2026-12-09 and 12-10
    with pytest.raises(ValidationError, match="--by must be one of"):
        report.build(ROWS, as_of=AS_OF, by="team")


def test_the_text_table_lists_every_row_the_total_and_the_apart_lines() -> None:
    text = report.to_text(report.build(ROWS, as_of=AS_OF))
    assert text.splitlines()[0] == "costs by attribution, 2026-11-11 to 2026-12-10 (30 days, USD, list price)"
    assert re.search(r"job:a\s+90\.00\s+90\.0%\s+36\.00", text)
    assert re.search(r"total\s+100\.00", text)
    assert "unpriced quantity (no list price): 5" in text
    assert "reported apart, never added: EUR 7" in text


def test_an_empty_window_reports_no_priced_usage() -> None:
    found = report.build([], as_of=AS_OF)
    assert found["rows"] == []
    assert found["currency"] == ""
    assert "no priced usage" in report.to_text(found)


def test_the_html_is_self_contained_and_carries_the_rows(tmp_path: Path) -> None:
    target = report.write_html(tmp_path / "out" / "costs.html", report.build(ROWS, as_of=AS_OF), table="a.b.costs")
    page = target.read_text(encoding="utf-8")
    assert "<script" not in page
    assert not re.search(r"(?:src|href)\s*=|@import|https?://", page)
    assert "job:a" in page
    assert "Cost by attribution" in page
    assert "<svg" in page


def test_the_html_by_day_draws_a_line(tmp_path: Path) -> None:
    page = report.write_html(tmp_path / "d.html", report.build(ROWS, as_of=AS_OF, by="day")).read_text(encoding="utf-8")
    assert "<polyline" in page


def test_a_partly_priced_row_is_counted_by_its_unpriced_quantity_as_fo005_does() -> None:
    partly = {**row("2026-12-09", "job:a", "JOBS", 30.0, 10.0), "unpriced_quantity": 4.0, "priced": False}
    found = report.build([partly], as_of=AS_OF)
    assert found["unpriced_quantity"] == unpriced_of(partly) == 4.0
    assert found["total_list_cost"] == 30.0
    old = row("2026-12-09", "job:a", "NEW", None, 5.0)
    assert report.build([old], as_of=AS_OF)["unpriced_quantity"] == unpriced_of(old) == 5.0
