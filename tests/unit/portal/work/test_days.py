"""The helper that gives the local day, in a zone behind UTC and in one ahead."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from bricksmith.portal.work import days
from tests.fixtures.portal_clock import AHEAD, BEHIND, clock_at

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize(("zone", "now"), [BEHIND, AHEAD], ids=["behind", "ahead"])
def test_a_day_and_an_instant_turn_into_each_other(tmp_path: Path, zone: str, now: str) -> None:
    here = datetime.fromisoformat(now)
    midnight = here.replace(hour=0, minute=0)
    with clock_at(tmp_path, zone, now):
        assert days.today() == here.date()
        assert datetime.fromisoformat(days.start_of(now[:10])) == midnight
        assert days.day_of(days.start_of(now[:10])) == now[:10]
        assert days.day_of((midnight - timedelta(seconds=1)).isoformat()) == str(here.date() - timedelta(days=1))
        assert days.day_of("soon") is None


def test_an_age_is_never_negative_and_a_text_that_is_no_date_has_none(tmp_path: Path) -> None:
    with clock_at(tmp_path, *BEHIND):
        assert [days.age_of(v) for v in ("2026-12-14", "2026-12-24", "2026-12-25")] == [10, 0, 0]
        assert [days.age_of(v) for v in (None, "", "soon", 7)] == [None] * 4
