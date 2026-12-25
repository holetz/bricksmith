"""The names of the freshness parity cases do not change with the clock.

pytest-xdist refuses the whole suite when two workers collect different names, so an id built from the time at import
fails CI for whatever is under test.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.contract

ROOT = Path(__file__).resolve().parents[2]
PARITY = "tests/jvm/test_freshness_sql_parity.py"

# Collects in a process whose ``datetime.now`` answers the instant given, set before the file is imported.
COLLECT_AT = """
import datetime, sys
import pytest

instant = datetime.datetime.fromisoformat(sys.argv[1])


class Clock(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)


datetime.datetime = Clock
sys.exit(pytest.main(["--collect-only", "-q", "-p", "no:cacheprovider", sys.argv[2]]))
"""


def collected_at(instant: str) -> list[str]:
    run = subprocess.run(
        [sys.executable, "-c", COLLECT_AT, instant, PARITY], cwd=ROOT, capture_output=True, text=True, check=False
    )
    assert run.returncode == 0, run.stdout + run.stderr
    return [line for line in run.stdout.splitlines() if line.startswith(f"{PARITY}::")]


def test_the_freshness_parity_ids_are_the_same_under_two_clocks() -> None:
    first = collected_at("2001-02-03T04:05:06+00:00")
    second = collected_at("2012-11-10T09:08:07+00:00")

    assert first == second
    assert [name.partition("[")[2] for name in first] == ["date]", "timestamp_ntz]", "timestamp]"]
