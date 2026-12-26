"""A clock set to one instant and one time zone, for the portal's code and for the project's real launcher alike."""

from __future__ import annotations

import datetime as dt
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Iterator

ASSETS = Path(__file__).parents[2] / ".agents" / "quenching" / "assets" / "bin"

#: Three hours behind UTC in the evening, and nine ahead in the morning: the UTC day is not the local one.
BEHIND = ("<-03>3", "2026-12-24T21:30:00-03:00")
AHEAD = ("<+09>-9", "2026-12-25T08:30:00+09:00")

#: Runs the real launcher, unchanged, with ``date.today()`` and ``datetime.now()`` moved by ``shift`` seconds.
MOVED_CQ = """import datetime, runpy, sys, time

real_date, real_datetime = datetime.date, datetime.datetime


class Of(type):
    def __instancecheck__(cls, found):
        return isinstance(found, cls.__mro__[1])


class Date(real_date, metaclass=Of):
    @classmethod
    def today(cls):
        return real_datetime.fromtimestamp(time.time() + {shift}).date()


class Datetime(real_datetime, metaclass=Of):
    @classmethod
    def now(cls, tz=None):
        return real_datetime.fromtimestamp(time.time() + {shift}, tz)


datetime.date, datetime.datetime = Date, Datetime
sys.path.insert(0, {assets!r})
sys.argv[0] = {cq!r}
runpy.run_path({cq!r}, run_name="__main__")
"""


@contextmanager
def clock_at(folder: Path, zone: str, instant: str) -> Iterator[Path]:
    """Set ``zone`` and the clock of every loaded portal module to ``instant``; yield a launcher on the same clock.

    The clock runs on from there: the launcher names its events by the microsecond.
    """
    shift = dt.datetime.fromisoformat(instant).timestamp() - time.time()

    class Moved(dt.datetime):
        @classmethod
        def now(cls, tz: dt.tzinfo | None = None) -> Moved:
            return cls.fromtimestamp(time.time() + shift, tz)

    launcher = folder / "moved-cq"
    launcher.write_text(MOVED_CQ.format(shift=shift, assets=str(ASSETS), cq=str(ASSETS / "cq")))
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("TZ", zone)
            time.tzset()
            for name, module in list(sys.modules.items()):
                if (
                    name.startswith(("bricksmith.portal.", "bricksmith.quality."))
                    and getattr(module, "datetime", None) is dt.datetime
                ):
                    patch.setattr(module, "datetime", Moved)
            yield launcher
    finally:
        time.tzset()
