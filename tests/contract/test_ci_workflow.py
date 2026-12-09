"""The CI workflow's shape: the whole suite stays the merge evidence, run in parallel, with no serial job chain.

Spec 519 slimmed CI without raising a time limit: the checks job no longer waits for the kernel job, the kernel job
builds and verifies the distributions that ship its JAR, and the suite runs over pytest-xdist workers under
coverage and in random order. These tests pin that shape so a later edit cannot quietly undo it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.contract

WORKFLOW = Path(__file__).parents[2] / ".github" / "workflows" / "ci.yml"
#: The time limits in force when spec 519 started; slimming never raises them.
CEILINGS = {"kernel": 20, "local-spark": 15, "checks": 15}


def _jobs() -> dict[str, Any]:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]


def _runs(job: str) -> list[str]:
    return [step["run"] for step in _jobs()[job]["steps"] if "run" in step]


def test_no_job_time_limit_is_raised() -> None:
    jobs = _jobs()
    assert set(jobs) == set(CEILINGS)
    for name, ceiling in CEILINGS.items():
        assert jobs[name]["timeout-minutes"] <= ceiling, name


def test_the_checks_job_waits_for_no_other_job() -> None:
    assert "needs" not in _jobs()["checks"]


def test_the_whole_suite_runs_in_parallel_in_random_order_under_coverage() -> None:
    tests = [run for run in _runs("checks") if "pytest" in run]
    assert len(tests) == 1
    command = tests[0].split()
    assert command[:3] == ["uv", "run", "pytest"]
    assert {"--random-order", "--numprocesses", "--cov"} <= set(command)
    # The full suite: no path, marker or keyword narrows the selection.
    assert not any(arg.startswith(("tests", "-m", "-k", "--deselect", "--lf")) for arg in command[3:])
    assert "uv run coverage report --skip-covered" in _runs("checks")


def test_the_kernel_job_verifies_the_distributions_that_ship_its_jar() -> None:
    runs = _runs("kernel")
    build = runs.index("python3 scripts/build_kernel.py")
    assert runs.index("uv build") > build
    assert runs.index("python3 scripts/verify_dist.py --dist dist --require-kernel") > runs.index("uv build")
    assert not any("upload-artifact" in step.get("uses", "") for step in _jobs()["kernel"]["steps"])
