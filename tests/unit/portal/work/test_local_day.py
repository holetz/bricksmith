"""The day of a spec is the local day of the machine, in a zone behind UTC and in one ahead, with the real launcher."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

import pytest

from bricksmith.portal.panel import PortalContext
from bricksmith.portal.panels.portfolio import Portfolio
from bricksmith.portal.panels.tasks import Tasks
from bricksmith.portal.work import GitStoreSource, QuenchingCliSource
from bricksmith.portal.work.approval import text_version
from tests.fixtures.portal_clock import AHEAD, BEHIND, clock_at

from . import test_deliveries
from .test_deliveries import _close, _source, store  # noqa: F401 - the fixture over the real launcher

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from bricksmith.portal.work import WorkSource
    from tests.fixtures.portal_work import FakeCq

pytestmark = pytest.mark.parametrize(("zone", "now"), [BEHIND, AHEAD], ids=["behind", "ahead"])


@contextmanager
def _at(folder: Path, zone: str, instant: str) -> Iterator[None]:
    """Start the portal and the launcher the ``store`` fixture runs at ``instant``."""
    with clock_at(folder, zone, instant) as launcher, pytest.MonkeyPatch.context() as patch:
        patch.setattr(test_deliveries, "CQ", launcher)
        yield


def _moved(instant: str, **by: float) -> str:
    return (datetime.fromisoformat(instant) + timedelta(**by)).isoformat()


def _sources(repo: Path) -> tuple[WorkSource, WorkSource]:
    return _source(repo), GitStoreSource(repo)


def test_the_age_counts_from_the_local_day_the_launcher_stamped(
    store: tuple[Path, Callable[..., None]],  # noqa: F811
    tmp_path: Path,
    zone: str,
    now: str,
) -> None:
    repo, run = store
    for n, moved in enumerate((0, -1, 1), 1):
        with _at(tmp_path, zone, _moved(now, days=moved)):
            run("new", f"s{n}", "--title", f"Bed {n}")
    with _at(tmp_path, zone, now):
        run("push")
        listed = _source(repo)._read(["list", "--full"])["specs"]  # noqa: SLF001
        assert [r["date"] for r in listed] == [_moved(now, days=moved)[:10] for moved in (0, -1, 1)]
        for work in _sources(repo):
            # today, yesterday, and a date later than today
            assert {s.id: s.age_days for s in work.specs()} == {"1": 0, "2": 1, "3": 0}, type(work).__name__
            assert [work.spec(i).summary.age_days for i in ("1", "2", "3")] == [0, 1, 0], type(work).__name__


def test_an_approval_is_dated_the_local_day(fake_cq: FakeCq, tmp_path: Path, zone: str, now: str) -> None:
    # the real launcher refuses a person's approval from an agent's session, so what the portal sends is checked
    fake_cq.reply("status 7", {"ok": True, "id": 7, "ready": {"ok": True, "missing": []}})
    fake_cq.reply("show 7", {"ok": True, "tasks": []})
    fake_cq.reply("waiting", {"ok": True, "groups": []})
    fake_cq.reply("record", {"ok": True})
    work = QuenchingCliSource(tmp_path, launcher=fake_cq.launcher)
    with clock_at(tmp_path, zone, now):
        assert work.approve("7", text_version(work.spec("7"))).ok
    sent = next(c["argv"] for c in fake_cq.calls() if "record" in c["argv"])
    assert [a for a in sent if a.startswith("date=")] == [f"date={now[:10]}"]


def test_a_spec_created_and_closed_in_one_evening_took_no_day(
    store: tuple[Path, Callable[..., None]],  # noqa: F811
    tmp_path: Path,
    zone: str,
    now: str,
) -> None:
    repo, run = store
    with _at(tmp_path, zone, now):
        for n in range(1, 6):  # five is what a median asks for
            run("new", f"s{n}", "--title", f"Bed {n}")
            _close(run, str(n))
        work = _source(repo)
        assert {(d.created, d.delivered) for d in work.deliveries(now[:10]).items} == {(now[:10], now[:10])}
        found = Portfolio(cast("Any", work)).deliveries(PortalContext(repo, None), {})  # type: ignore[arg-type]
        assert (found["count"], found["median_days"]) == (5, 0)


def test_the_window_of_the_deliveries_starts_with_its_first_local_day(
    store: tuple[Path, Callable[..., None]],  # noqa: F811
    tmp_path: Path,
    zone: str,
    now: str,
) -> None:
    repo, run = store
    first = _moved(now, days=-29)[:10]
    midnight = f"{first}T00:00:00{now[-6:]}"
    for n, minutes in enumerate((-30, 30), 1):  # the last half hour before the window, and its first
        with _at(tmp_path, zone, _moved(midnight, minutes=minutes)):
            run("new", f"s{n}", "--title", f"Bed {n}")
            _close(run, str(n))
    with _at(tmp_path, zone, now):
        work = _source(repo)
        found = Portfolio(cast("Any", work)).deliveries(PortalContext(repo, None), {})  # type: ignore[arg-type]
        assert (found["since"], found["count"]) == (first, 1)
        assert [d.spec for d in work.deliveries(first).items] == ["2"]


def test_an_epic_is_late_the_local_day_after_its_target(
    store: tuple[Path, Callable[..., None]],  # noqa: F811
    tmp_path: Path,
    zone: str,
    now: str,
) -> None:
    repo, run = store
    today, yesterday = now[:10], _moved(now, days=-1)[:10]
    with _at(tmp_path, zone, now):
        for epic, target in (("1", today), ("3", yesterday)):
            run("new", f"e{epic}", "--title", f"Plant row {epic}", "--level", "epic")
            run("new", f"m{epic}", "--title", f"Dig row {epic}")
            run("link", "add", epic, str(int(epic) + 1))
            run("target", epic, target)
        work, ctx = cast("Any", _source(repo)), PortalContext(repo, None)  # type: ignore[arg-type]
        tasks, portfolio = Tasks(work), Portfolio(work)
        assert [tasks.epic(ctx, {"id": i})["health"]["key"] for i in ("1", "3")] == ["undated", "late"]
        rows = {r["id"]: r["past_target"] for r in portfolio.portfolio(ctx, {})["rows"]}
        assert rows == {"1": False, "3": True}
        assert portfolio.gantt(ctx, {})["today"] == today
