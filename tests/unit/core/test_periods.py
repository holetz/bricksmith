"""Processing periods normalise a date to its period end, shift back by lag and expand ranges."""

from __future__ import annotations

from datetime import date

import pytest

from bricksmith.errors import ValidationError
from bricksmith.params import (
    PERIOD_TYPES,
    DateWindow,
    Period,
    expand_periods,
    parse_period_argument,
    period_of,
    require_period_type,
    shift_period,
)


@pytest.mark.parametrize(
    ("period_type", "start", "end"),
    [
        ("day", date(2026, 11, 28), date(2026, 11, 28)),
        ("week_end", date(2026, 11, 23), date(2026, 11, 29)),
        ("month_end", date(2026, 11, 1), date(2026, 11, 30)),
        ("quarter_end", date(2026, 10, 1), date(2026, 12, 31)),
        ("year_end", date(2026, 1, 1), date(2026, 12, 31)),
    ],
)
def test_period_of_normalises_to_the_period_end(period_type: str, start: date, end: date) -> None:
    period = period_of(date(2026, 11, 28), period_type)
    assert period == Period(period_type, start, end)
    assert period.key == end.isoformat()
    assert period.to_dict() == {"end": end.isoformat(), "start": start.isoformat(), "type": period_type}


def test_week_ends_on_sunday() -> None:
    assert period_of(date(2026, 11, 29), "week_end").end == date(2026, 11, 29)
    assert period_of(date(2026, 11, 30), "week_end").end == date(2026, 12, 6)


def test_february_and_leap_years() -> None:
    assert period_of(date(2028, 2, 3), "month_end").end == date(2028, 2, 29)
    assert period_of(date(2027, 2, 3), "month_end").end == date(2027, 2, 28)


@pytest.mark.parametrize(
    ("period_type", "lag", "end"),
    [
        ("day", 1, date(2026, 11, 27)),
        ("week_end", 1, date(2026, 11, 22)),
        ("month_end", 1, date(2026, 10, 31)),
        ("month_end", 11, date(2025, 12, 31)),
        ("quarter_end", 1, date(2026, 9, 30)),
        ("quarter_end", 4, date(2025, 12, 31)),
        ("year_end", 1, date(2025, 12, 31)),
        ("month_end", 0, date(2026, 11, 30)),
    ],
)
def test_shift_period_goes_back_lag_periods(period_type: str, lag: int, end: date) -> None:
    shifted = shift_period(period_of(date(2026, 11, 28), period_type), lag)
    assert shifted == period_of(end, period_type)
    assert shifted.end == end


def test_shift_crosses_short_months() -> None:
    assert shift_period(period_of(date(2026, 3, 31), "month_end"), 1).end == date(2026, 2, 28)


@pytest.mark.parametrize("lag", [-1, True, 1.5])
def test_shift_rejects_a_bad_lag(lag: object) -> None:
    with pytest.raises(ValidationError, match="lag"):
        shift_period(period_of(date(2026, 1, 1), "day"), lag)  # pyright: ignore[reportArgumentType]


def test_expand_lists_every_period_end_in_the_range_oldest_first() -> None:
    months = expand_periods(date(2026, 1, 15), date(2026, 4, 30), "month_end")
    assert [p.key for p in months] == ["2026-01-31", "2026-02-28", "2026-03-31", "2026-04-30"]
    days = expand_periods(date(2026, 2, 27), date(2026, 3, 2), "day")
    assert [p.key for p in days] == ["2026-02-27", "2026-02-28", "2026-03-01", "2026-03-02"]
    weeks = expand_periods(date(2026, 11, 23), date(2026, 12, 12), "week_end")
    assert [p.key for p in weeks] == ["2026-11-29", "2026-12-06"]
    assert expand_periods(date(2026, 1, 1), date(2026, 1, 30), "month_end") == ()
    assert [p.key for p in expand_periods(date(2026, 1, 1), date(2026, 12, 31), "quarter_end")] == [
        "2026-03-31",
        "2026-06-30",
        "2026-09-30",
        "2026-12-31",
    ]


def test_expand_rejects_an_inverted_range() -> None:
    with pytest.raises(ValidationError, match="after end"):
        expand_periods(date(2026, 2, 1), date(2026, 1, 1), "day")


def test_period_types() -> None:
    assert PERIOD_TYPES == ("day", "week_end", "month_end", "quarter_end", "year_end")
    assert require_period_type("month_end") == "month_end"
    with pytest.raises(ValidationError, match="period must be one of"):
        require_period_type("monthly")
    with pytest.raises(ValidationError):
        period_of(date(2026, 1, 1), "fortnight")


def test_parse_period_argument() -> None:
    assert parse_period_argument("2026-11-28") == DateWindow(date(2026, 11, 28), date(2026, 11, 28))
    assert parse_period_argument("2026-01-01..2026-03-31") == DateWindow(date(2026, 1, 1), date(2026, 3, 31))
    for bad in ("2026-13-01", "2026-01-01..", "2026-03-01..2026-01-01"):
        with pytest.raises(ValidationError):
            parse_period_argument(bad)
