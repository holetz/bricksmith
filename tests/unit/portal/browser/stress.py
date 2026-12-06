"""Run the portal's browser tests repeatedly under a CPU-burning load; exit with the code of the first red run.

``uv run python -m tests.unit.portal.browser.stress --runs 10`` starts one busy-loop process per core (``--burners``
changes the count), runs ``pytest tests/unit/portal/browser`` ``--runs`` times while they spin, stops them and
prints one line per run. It is a manual proof, never part of the gate: a deterministic browser test stays green
however slow the machine is.
"""

from __future__ import annotations

import argparse
import multiprocessing
import os
import subprocess
import sys
import time

PACKAGE = "tests/unit/portal/browser"


def burn() -> None:
    """Spin forever; the parent terminates it."""
    while True:
        pass


def main(argv: list[str] | None = None) -> int:
    """Start the burners, run the package ``--runs`` times, stop the burners and return the first failing code."""
    parser = argparse.ArgumentParser(description="Run the browser tests repeatedly under a CPU-burning load.")
    parser.add_argument("--runs", type=int, default=10, help="how many times to run the package (default 10)")
    parser.add_argument("--burners", type=int, default=os.cpu_count() or 1, help="busy-loop processes (default: cores)")
    parser.add_argument("--target", default=PACKAGE, help=f"what pytest runs (default {PACKAGE})")
    parser.add_argument("pytest_args", nargs="*", help="extra pytest arguments (after --)")
    args = parser.parse_args(argv)
    from playwright.sync_api import sync_playwright  # noqa: PLC0415 - only the proof needs it

    with sync_playwright() as driver:
        driver.chromium.launch().close()  # a missing browser would turn every run into skips, not a proof
    burners = [multiprocessing.Process(target=burn, daemon=True) for _ in range(args.burners)]
    for burner in burners:
        burner.start()
    worst = 0
    try:
        for run in range(1, args.runs + 1):
            started = time.monotonic()
            command = [sys.executable, "-m", "pytest", args.target, "-q", "-p", "no:cacheprovider", *args.pytest_args]
            code = subprocess.run(command, check=False).returncode
            sys.stdout.write(f"stress run {run}/{args.runs}: exit {code} in {time.monotonic() - started:.0f} s\n")
            sys.stdout.flush()
            worst = worst or code
    finally:
        for burner in burners:
            burner.terminate()
        for burner in burners:
            burner.join()
    return worst


if __name__ == "__main__":
    sys.exit(main())
