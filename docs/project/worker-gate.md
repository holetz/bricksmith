---
type: project
title: "The worker gate and pytest-xdist"
description: "The affected-tests gate a worker runs before opening a pull request, and the CI suite split over pytest-xdist workers with its measured proof."
resource: "scripts/verify_affected.sh, tests/contract/test_verify_affected.py"
timestamp: "2026-12-09T16:00:00-03:00"
audience: both
authority: current
---

# The worker gate and pytest-xdist

`scripts/verify_affected.sh` is the fast gate a worker runs while building. It sits beside
`scripts/verify_repo.sh` and never replaces it: the full suite, run by CI and by `verify_repo.sh`, stays the merge
evidence. CI runs that full suite over pytest-xdist workers (see [The CI suite under pytest-xdist](#the-ci-suite-under-pytest-xdist));
`verify_repo.sh` stays serial.

## What it runs

1. The browser gate, exactly as `verify_repo.sh` (`BRICKSMITH_SKIP_BROWSER_TESTS=1` is the same opt-out).
2. `ruff check`, `ruff format --check` and `pyright`, always in full.
3. `bricksmith tasks affected --base origin/main --json`, then pytest on the test files it selects.

It prints one line, `verify_affected: pytest mode=<mode> against <base> — <reason>`, saying what it chose and why.

| Situation | Mode | Pytest runs |
| --- | --- | --- |
| The selector lists tests | `affected` | those files only |
| The selector selects everything (a `pyproject.toml`, `conftest.py` or unknown path changed, or a changed module reaches the root conftest or a conftest with a hook; a conftest below a tests root selects only its own directory) | `full` | the whole suite |
| The selector fails, the base ref is missing, or its output is unreadable | `full` | the whole suite |
| No test selected although a `.py` file changed | `full` | the whole suite |
| No test selected and no `.py` file changed (documentation only) | `none` | nothing; lint and types still ran |
| `BRICKSMITH_VERIFY_FULL=1` | `full` | the whole suite, without asking the selector |

`BRICKSMITH_VERIFY_BASE` changes the base ref (default `origin/main`). The decision is pinned by
`tests/contract/test_verify_affected.py`, which runs the script against a stand-in `uv`.

The JSON form of the selector is read, not `--only tests`: it carries `everything`, `changed` and `reasons`, which the
fallback rules and the printed reason need.

## Measured

- On this spec's own branch (three changed files), `scripts/verify_affected.sh` selected 6 test files, ran 73 tests and took 2m15s wall clock (`/usr/bin/time -v scripts/verify_affected.sh`, exit 0). The full suite takes 8–22 minutes on the same host.
- The selection depends on the change: a one-line change in `src/bricksmith/tasks/sqltext.py` selects 263 of 564 test files, one in `src/bricksmith/monitor/cli.py` selects 141, and one in `src/bricksmith/runner/milestones.py` selects everything because a test conftest imports it (`bricksmith tasks affected --base origin/main --json`, keys `everything` and `tests`).

## The CI suite under pytest-xdist

Spec 519 slimmed CI without raising a time limit or narrowing the suite (`tests/contract/test_ci_workflow.py` pins the
shape):

- `checks` no longer waits for `kernel`. The only steps that needed the kernel JAR, `uv build` and
  `scripts/verify_dist.py --dist dist --require-kernel`, run in `kernel`, which builds the JAR; the artifact hand-off is
  gone. The suite never needed the JAR: `tests/jvm` skips without classic pyspark, which the project environment lacks.
- `checks` runs the whole suite as `uv run pytest --random-order --numprocesses auto --cov --cov-report=`
  (`pytest-xdist` and `pytest-cov` are development dependencies). pytest-cov combines the workers' coverage and applies
  `[tool.coverage.report] fail_under`; the `coverage report --skip-covered` step after it is unchanged.
- `local-spark` is unchanged and runs beside the other two.

`tests/conftest.py` was already written for workers (one basetemp per pytest process, git isolation in each worker),
each browser harness binds its own ephemeral port, and `tests/contract/test_dist.py` builds into its own temporary
directory, so no test is pinned to one worker.

### Measured

Before, on main at the base of spec 519 (run 48369535741, `gh run view 48369535741 --json jobs`): `kernel` 110 s, then
`checks` 449 s, of which the test step took 363 s (10057 passed, 192 skipped, total coverage 93 %); `local-spark` 292 s
beside them. The run took 562 s from first job start to last job end, the `kernel` → `checks` chain being the critical
path. Five other green runs that day gave `checks` 493–580 s with a test step of 393–466 s.

Identical counts, on one tree and one host:

| Run | Command | Passed | Skipped |
| --- | --- | --- | --- |
| Serial | `BRICKSMITH_REQUIRE_BROWSER=1 uv run coverage run -m pytest --random-order` | 10153 | 171 |
| Parallel, first | `BRICKSMITH_REQUIRE_BROWSER=1 uv run pytest --random-order -n 4 --cov --cov-report=` | 10157 | 171 |
| Parallel, second | the same command again | 10157 | 171 |

The serial run collected before `tests/contract/test_ci_workflow.py` (4 tests) existed; with it the three runs report
identical counts, and both parallel runs passed the coverage floor (93 %). The host was shared with other workers'
gates during these runs, so their durations are not before/after evidence; CI's are.

After: the pull request's own CI run, read the same way, is quoted in spec 519's `## Discoveries`.

### What stays slow, and why

- `local-spark` spends most of its time in `tests/unit/execution/test_task_queue_delta.py`: locally 190 s and 148 s
  for its two tests out of 490 s (`python3 scripts/local_spark_check.py --durations=30 <its files>`). They prove lease
  recovery across real worker processes on Delta; a shorter lease would risk the flake the queue exists to survive.
- The slowest tests of the main suite (`pytest --durations`) are `tests/contract/test_dist.py` (builds and installs the
  distributions), the MLflow model round trips in `tests/unit/mlops/` and the Docker PostgreSQL test. Under xdist they
  run beside the rest instead of in series.
- `verify_repo.sh` stays serial: on a shared host it runs beside other workers' gates, and parallel workers there
  would compete for the cores those gates use.
