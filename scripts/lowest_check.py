"""Run the unit tests against the lowest versions the declared ranges allow.

Usage: ``python scripts/lowest_check.py [pytest args...]``. It resolves every extra and the ``remote`` group as
direct requirements, at the lowest version their ranges admit (``uv --resolution lowest-direct``), in an isolated
environment with the test tools at floors of their own, and runs ``tests/unit`` there, so a floor that the code no
longer supports fails here. Where an extra and the ``remote`` group declare the same package, the extra's range is the
one resolved: the group may ask a higher floor for the lock, and users install the extra.
``docs/project/compatibility.md`` quotes the result.
"""

from __future__ import annotations

import itertools
import re
import subprocess
import sys
import tomllib

from bootstrap import ROOT

TESTS = ("tests/unit",)
#: What the unit tests need besides the extras and the ``remote`` group, each with a floor of its own: the dev group
#: declares most of them unbounded, and ``lowest-direct`` would resolve those to releases from a decade ago.
TEST_TOOLS = (
    "pytest>=9",
    "pytest-xdist>=3.8",
    "pytest-random-order>=1.2",
    "pytest-cov>=7",
    "coverage>=7",
    "httpx>=0.29",
    "pandas>=2.3",
    "playwright>=1.65",
    "copier>=9.19.1",
    "jsonschema>=4",
    "pyyaml>=6.0.2",
    "ruff>=0.17.6",
    "pyright>=1.1.414",
)


def _package(requirement: str) -> str:
    return re.split(r"[^A-Za-z0-9._-]", requirement, maxsplit=1)[0]


def declared_requirements() -> list[str]:
    """Return the extras' requirements and those of packages only the ``remote`` group declares, once each, in order."""
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    extras = [*itertools.chain.from_iterable(data["project"]["optional-dependencies"].values())]
    declared = {_package(requirement) for requirement in extras}
    remote = [r for r in data["dependency-groups"]["remote"] if _package(r) not in declared]
    return list(dict.fromkeys([*extras, *remote]))


def command(argv: list[str]) -> list[str]:
    """Return the isolated lowest-direct pytest command for the given pytest arguments.

    The declared requirements enter as ``--with`` so they are *direct* to the resolution (the project's own dev group
    would drag unbounded test tools to their oldest releases), and the project itself is installed editable.
    """
    withs = [*declared_requirements(), *TEST_TOOLS]
    return [
        "uv",
        "run",
        "--isolated",
        "--no-project",
        "--resolution",
        "lowest-direct",
        "--with-editable",
        ".",
        *(arg for requirement in withs for arg in ("--with", requirement)),
        "pytest",
        "-q",
        "-rfEs",
        "--numprocesses",
        "auto",
        *(argv or TESTS),
    ]


def main(argv: list[str]) -> int:
    """Run the unit tests at the lowest declared versions and return pytest's exit code."""
    return subprocess.run(command(argv), cwd=ROOT, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
