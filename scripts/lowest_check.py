"""Run the unit tests against the lowest versions the declared ranges allow.

Usage: ``python scripts/lowest_check.py [pytest args...]``. It resolves every direct dependency, the extras and the
dev group included, at the lowest version its range admits (``uv --resolution lowest-direct``) in an isolated
environment and runs ``tests/unit`` there, so a floor that the code no longer supports fails here. It prints the
versions it resolved, which ``docs/project/compatibility.md`` quotes.
"""

from __future__ import annotations

import subprocess
import sys

from bootstrap import ROOT

TESTS = ("tests/unit",)


def command(argv: list[str]) -> list[str]:
    """Return the isolated lowest-direct pytest command for the given pytest arguments."""
    return [
        "uv",
        "run",
        "--isolated",
        "--resolution",
        "lowest-direct",
        "--all-extras",
        "pytest",
        "-q",
        "-rs",
        "--numprocesses",
        "auto",
        *(argv or TESTS),
    ]


def main(argv: list[str]) -> int:
    """Run the unit tests at the lowest declared versions and return pytest's exit code."""
    return subprocess.run(command(argv), cwd=ROOT, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
