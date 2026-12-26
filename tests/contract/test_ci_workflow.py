"""The CI workflow's shape: the whole suite stays the merge evidence, run in parallel, with no serial job chain.

Spec 519 slimmed CI without raising a time limit: the checks job no longer waits for the kernel job, the kernel job
builds and verifies the distributions that ship its JAR, and the suite runs over pytest-xdist workers under
coverage and in random order. These tests pin that shape so a later edit cannot quietly undo it. Only the limit of
``checks`` was raised later (see ``CEILINGS``).
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from tests.unit import browser_gate

if TYPE_CHECKING:
    from collections.abc import Callable

pytestmark = pytest.mark.contract

WORKFLOW = Path(__file__).parents[2] / ".github" / "workflows" / "ci.yml"
WORKFLOWS = WORKFLOW.parent
#: The time limits in force when spec 519 started; slimming never raises them. The owner raised ``checks`` from 15 to 25
#: on 2026-12-26: green runs took up to 881 of its 900 seconds, and a good branch was cut at the limit.
CEILINGS = {"kernel": 20, "local-spark": 15, "checks": 25, "extras": 20}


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


def _checks_steps() -> list[dict[str, Any]]:
    return _jobs()["checks"]["steps"]


def _step_index(predicate: Callable[[dict[str, Any]], bool]) -> int:
    return next(i for i, step in enumerate(_checks_steps()) if predicate(step))


def test_the_playwright_install_is_cached_and_needs_no_apt_fetch_on_a_warm_cache() -> None:
    """Spec 523: a slow Ubuntu mirror took the apt step from 20 s to 571 s, so the .debs and the browser are cached."""
    steps = _checks_steps()
    cache = _step_index(lambda s: s.get("uses", "").startswith("actions/cache@"))
    install = _step_index(lambda s: s.get("run") == "scripts/ci_playwright_deps.sh")
    tests = _step_index(lambda s: "pytest" in s.get("run", ""))
    assert cache < install < tests
    # Pinned by a full commit SHA with the version as a comment, like every action this spec adds.
    uses = steps[cache]["uses"]
    assert re.fullmatch(r"actions/cache@[0-9a-f]{40}", uses), uses
    assert re.search(rf"{re.escape(uses)} # v\d+", WORKFLOW.read_text(encoding="utf-8"))
    # Both the browser and the apt archives are restored, keyed on the Playwright version.
    assert {"~/.cache/ms-playwright", "~/.cache/apt-archives"} <= set(steps[cache]["with"]["path"].split())
    assert "steps.playwright.outputs.version" in steps[cache]["with"]["key"]
    assert any(s.get("id") == "playwright" for s in steps[:cache])
    # No step installs the system libraries through an uncached apt download, and the script never skips a failure.
    assert not any("--with-deps" in run for run in _runs("checks"))
    script = (WORKFLOW.parents[2] / "scripts" / "ci_playwright_deps.sh").read_text(encoding="utf-8")
    assert "set -euo pipefail" in script
    assert "--no-download" in script
    # apt leaves root-owned entries in the archive directory; without the chown actions/cache cannot save it.
    assert 'chown -R "$(id -u):$(id -g)" "$archives"' in script


def test_the_local_spark_job_restores_warms_and_saves_the_ivy_cache_before_the_tests() -> None:
    """Spec 603: Maven did not answer at Spark start, so delta-spark is cached and pre-resolved with retries."""
    steps = _jobs()["local-spark"]["steps"]

    def index(predicate: Callable[[dict[str, Any]], bool]) -> int:
        return next(i for i, step in enumerate(steps) if predicate(step))

    restore = index(lambda s: s.get("uses", "").startswith("actions/cache/restore@"))
    warm = index(lambda s: s.get("run") == "python3 scripts/local_spark_check.py --warm")
    save = index(lambda s: s.get("uses", "").startswith("actions/cache/save@"))
    tests = index(lambda s: s.get("run") == "python3 scripts/local_spark_check.py")
    assert restore < warm < save < tests
    # The same pinned actions/cache release as the checks job, the same paths and key on both sides.
    sha = _checks_steps()[_step_index(lambda s: s.get("uses", "").startswith("actions/cache@"))]["uses"].split("@")[1]
    assert steps[restore]["uses"] == f"actions/cache/restore@{sha}"
    assert steps[save]["uses"] == f"actions/cache/save@{sha}"
    assert steps[restore]["with"] == steps[save]["with"]
    # Spark 4 keeps its Ivy repository in ~/.ivy2.5.2; the key follows the pins scripts/local_spark_check.py owns.
    assert set(steps[restore]["with"]["path"].split()) == {"~/.ivy2.5.2/cache", "~/.ivy2.5.2/jars"}
    assert "hashFiles('scripts/local_spark_check.py')" in steps[restore]["with"]["key"]
    # Saved only on a miss of this very restore.
    assert steps[save]["if"] == f"steps.{steps[restore]['id']}.outputs.cache-hit != 'true'"


def test_a_missing_browser_library_still_fails_the_suite_loudly() -> None:
    tests = _checks_steps()[_step_index(lambda s: "pytest" in s.get("run", ""))]
    assert tests["env"]["BRICKSMITH_REQUIRE_BROWSER"] == "1"


@pytest.mark.parametrize("name", ["ci.yml", "copilot-setup-steps.yml"])
def test_every_action_is_pinned_by_commit_sha_with_the_version_as_a_comment(name: str) -> None:
    """Spec 523 task 2.1 (#526): a movable tag can change under the workflow, a commit SHA cannot."""
    lines = (WORKFLOWS / name).read_text(encoding="utf-8").splitlines()
    uses = [line for line in lines if re.match(r"\s*(- )?uses:", line)]
    assert uses, name
    for line in uses:
        assert re.search(r"uses: [\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d[\w.]*$", line), line


def test_the_extras_job_syncs_the_remote_group_and_runs_the_unit_tests() -> None:
    """Spec 531: the declared ranges are tested where the heavy integrations are installed."""
    job = _jobs()["extras"]
    assert "needs" not in job
    runs = _runs("extras")
    assert "uv sync --locked --group remote" in runs
    first_pytest = next(i for i, run in enumerate(runs) if run.startswith("uv run pytest"))
    assert runs.index("uv sync --locked --group remote") < first_pytest
    check = runs.index("uv run python scripts/extras_check.py")
    assert runs.index("uv sync --locked --group remote") < check < first_pytest
    tests = [run for run in runs if run.startswith("uv run pytest")]
    assert len(tests) == 1
    assert tests[0].startswith("uv run pytest tests/unit")
    assert job["env"]["EXTRAS_SKIP_BUDGET"] == "33"
    # Same pinned actions as the other jobs; the workflow-level permissions stay read-only.
    assert yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["permissions"] == {"contents": "read"}


def test_a_failing_pytest_fails_the_extras_step_under_the_shell_github_uses(tmp_path: Path) -> None:
    """Spec 549: `| tee` must not mask pytest's exit status; `shell: bash` is `bash -eo pipefail` on GitHub."""
    step = next(s for s in _jobs()["extras"]["steps"] if s.get("run", "").startswith("uv run pytest"))
    # GitHub: an unset shell is `bash -e {0}`, `shell: bash` is `bash --noprofile --norc -eo pipefail {0}`.
    flags = ["--noprofile", "--norc", "-eo", "pipefail"] if step.get("shell") == "bash" else ["-e"]
    run = re.sub(r"^uv run pytest[^|]*", "false ", step["run"])
    assert "| tee" in run
    result = subprocess.run(["bash", *flags, "-c", run], cwd=tmp_path, capture_output=True, text=True, check=False)
    assert result.returncode != 0, "a failing pytest left the extras step green"


def _skip_budget(tmp_path: Path, log: str, budget: str) -> subprocess.CompletedProcess[str]:
    step = next(s for s in _jobs()["extras"]["steps"] if "EXTRAS_SKIP_BUDGET" in s.get("run", ""))
    (tmp_path / "extras-pytest.log").write_text(log, encoding="utf-8")
    # GitHub's shell for a step with no `shell:` key is `bash -e {0}`.
    return subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        cwd=tmp_path,
        env={"EXTRAS_SKIP_BUDGET": budget, "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )


def _skipped(count: int, reason: str) -> str:
    return f"SKIPPED [{count}] tests/unit/test_x.py:1: {reason}\n"


#: The reason the browser fixtures skip with, as the gate module words it today.
NO_BROWSER = browser_gate.unavailable(RuntimeError("BrowserType.launch: Executable doesn't exist at /x (y)"))


@pytest.mark.parametrize(
    ("log", "counted", "left_out", "returncode"),
    [
        pytest.param(
            _skipped(193, NO_BROWSER) + _skipped(32, "no local Spark session") + "9 passed, 225 skipped in 1s\n",
            32,
            193,
            0,
            id="browser-left-out",
        ),
        pytest.param(_skipped(33, "live mode") + "9 passed, 33 skipped in 1s\n", 33, 0, 0, id="at-the-limit"),
        pytest.param(_skipped(34, "live mode") + "9 passed, 34 skipped in 1s\n", 34, 0, 1, id="over-the-limit"),
        pytest.param("10049 passed in 1s\n", 0, 0, 0, id="no-skip"),
        pytest.param(
            _skipped(41, "Playwright's Firefox is not available (x)") + "9 passed, 41 skipped in 1s\n",
            41,
            0,
            1,
            id="changed-reason-counts",
        ),
        pytest.param(
            _skipped(1, NO_BROWSER) + "SKIPPED unreadable\n9 passed, 42 skipped in 1s\n",
            41,
            1,
            1,
            id="unread-skips-count",
        ),
    ],
)
def test_the_extras_skip_budget_counts_every_skip_but_the_missing_browser(
    tmp_path: Path, log: str, counted: int, left_out: int, returncode: int
) -> None:
    result = _skip_budget(tmp_path, log, _jobs()["extras"]["env"]["EXTRAS_SKIP_BUDGET"])
    assert result.returncode == returncode, result.stdout + result.stderr
    assert f"skipped: {counted}, budget: 33 (browser skips left out: {left_out})" in result.stdout


@pytest.mark.parametrize(
    "log",
    [
        pytest.param("9 passed, 3 skipped in 1s\n", id="no-skipped-line"),
        pytest.param(_skipped(3, NO_BROWSER), id="no-summary"),
    ],
)
def test_the_extras_skip_budget_fails_closed_on_a_log_it_cannot_read(tmp_path: Path, log: str) -> None:
    result = _skip_budget(tmp_path, log, "40")
    assert result.returncode != 0, result.stdout + result.stderr
