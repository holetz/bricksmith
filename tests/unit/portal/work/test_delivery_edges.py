"""Deliveries at the edges of a day: an instant no calendar day holds, and a window that starts as the clocks change."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import pytest

from bricksmith.portal.panel import Partial, PortalContext
from bricksmith.portal.panels.portfolio import Portfolio
from tests.fixtures.portal_clock import AHEAD, BEHIND

from .test_deliveries import _close, _source, store  # noqa: F401 - the fixture over the real launcher
from .test_local_day import _at

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


@pytest.mark.parametrize(
    ("clock", "edge"),
    [(BEHIND, "0001-01-01T00:00:00Z"), (AHEAD, "9999-12-31T23:59:59Z")],
    ids=["behind", "ahead"],
)
def test_an_instant_past_the_calendar_leaves_only_its_own_spec_untold(
    store: tuple[Path, Callable[..., None]],  # noqa: F811
    tmp_path: Path,
    clock: tuple[str, str],
    edge: str,
) -> None:
    repo, run = store
    with _at(tmp_path, *clock):
        for n in range(1, 4):
            run("new", f"s{n}", "--title", f"Bed {n}")
            _close(run, str(n))
        work = _source(repo)
        real = work._run  # noqa: SLF001

        def edged(args: list[str], stdin: str | None = None) -> tuple[int, Any]:
            code, payload = real(args, stdin)
            for event in payload["events"] if args[0] == "activity" else ():
                event["at"] = edge if event["spec"] == 2 else event["at"]
            return code, payload

        work._run = edged  # type: ignore[method-assign]  # noqa: SLF001
        found = work.deliveries(clock[1][:10])
        assert ([d.spec for d in found.items], found.untold) == (["1", "3"], 1)
        shown = Portfolio(cast("Any", work)).deliveries(PortalContext(repo, None), {})  # type: ignore[arg-type]
        assert isinstance(shown, Partial)
        assert shown["count"] == 2


@pytest.mark.parametrize("clock", [BEHIND, AHEAD], ids=["behind", "ahead"])
def test_a_window_from_the_first_or_the_last_day_of_the_calendar_is_read(
    store: tuple[Path, Callable[..., None]],  # noqa: F811
    tmp_path: Path,
    clock: tuple[str, str],
) -> None:
    repo, run = store
    with _at(tmp_path, *clock):
        run("new", "s1", "--title", "Label the trays")
        _close(run, "1")
        assert [d.spec for d in _source(repo).deliveries("0001-01-01").items] == ["1"]
        assert _source(repo).deliveries("9999-12-31").items == ()


#: The rules of two zones, written out so that the zone files of the machine do not matter.
SANTIAGO = "<-04>4<-03>,M9.1.6/24,M4.1.6/24"  # 2026-09-06 starts at 01:00: midnight is skipped
AZORES = "<-01>1<+00>,M3.5.0/0,M10.5.0/1"  # 2026-10-25 has 00:00 to 01:00 twice


@pytest.mark.parametrize(
    ("clock", "before", "inside"),
    [
        ((SANTIAGO, "2026-10-05T12:00:00-03:00"), "2026-09-05T23:30:00-04:00", ["2026-09-06T01:30:00-03:00"]),
        (
            (AZORES, "2026-11-23T12:00:00-01:00"),
            "2026-10-24T23:30:00+00:00",
            ["2026-10-25T00:30:00+00:00", "2026-10-25T00:30:00-01:00"],
        ),
    ],
    ids=["skipped-midnight", "repeated-midnight"],
)
def test_a_window_that_starts_as_the_clocks_change_holds_the_whole_day(
    store: tuple[Path, Callable[..., None]],  # noqa: F811
    tmp_path: Path,
    clock: tuple[str, str],
    before: str,
    inside: list[str],
) -> None:
    repo, run = store
    for n, moment in enumerate((before, *inside), 1):
        with _at(tmp_path, clock[0], moment):
            run("new", f"s{n}", "--title", f"Bed {n}")
            _close(run, str(n))
    first = inside[0][:10]
    with _at(tmp_path, *clock):
        work = _source(repo)
        found = Portfolio(cast("Any", work)).deliveries(PortalContext(repo, None), {})  # type: ignore[arg-type]
        assert (found["since"], found["count"]) == (first, len(inside))
        assert {(d.created, d.delivered) for d in work.deliveries(first).items} == {(first, first)}
