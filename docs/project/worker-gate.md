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
3. `bricksmith tasks affected --base origin/main --json`, then pytest on the test files it selects, up to
   `MAX_TEST_FILES` (150) of them, a browser test file (one in a `browser` folder) counted as `BROWSER_FILE_WEIGHT` (12).

A selection this machine cannot finish in time is not run. The script runs the tests of the changed files only, says in
one line that the rest of the suite belongs to the pull request's CI, and exits **20** (`CI_ONLY_EXIT`). Exit 20 is not
a pass: push and read CI. It never stands for a failure: a failing test ends the script with pytest's own status, and
a failing lint or type check with its tool's.

It prints one line, `verify_affected: pytest mode=<mode> against <base> — <reason>`, saying what it chose and why.

| Situation | Mode | Pytest runs | Exit |
| --- | --- | --- | --- |
| The selector lists test files that count up to 150 | `affected` | those files only | pytest's |
| The selector lists files that count more than 150 | `ci` | the tests of the changed files | 20 |
| The selector selects everything (a `pyproject.toml`, `conftest.py` or unknown path changed, a module was deleted or renamed, or a changed module reaches the root conftest or a conftest with a hook; a conftest below a tests root selects only its own directory) | `ci` | the tests of the changed files | 20 |
| The selector fails, the base ref is missing, or its output is unreadable | `ci` | the changed test files `git` names | 20 |
| No test selected although a `.py` file changed | `ci` | the tests of the changed files | 20 |
| No test selected and no `.py` file changed (documentation only, or nothing) | `none` | nothing; lint and types still ran | 0 |
| `BRICKSMITH_VERIFY_FULL=1` | `full` | the whole suite, without asking the selector, however long it takes | pytest's |

The tests of the changed files are the changed test files and the selected test files that name a changed module
(`pkg.module`, or `from pkg import module`). When those count more than 150, only the changed test files run, and of them only as many as fit. With none,
pytest does not run at all.

`BRICKSMITH_VERIFY_BASE` changes the base ref (default `origin/main`). The decision is pinned by
`tests/contract/test_verify_affected.py`, which runs the script against a stand-in `uv`.

The JSON form of the selector is read, not `--only tests`: it carries `everything`, `changed` and `reasons`, which the
fallback rules and the printed reason need.

## Measured

The limit comes from two serial runs on the 12-core worker host, neither at rest:

- 94 affected files (the diff of spec 672), load falling from 16 to 5: 2102 tests passed in 712 s. Its 36 browser files
  took 644 s (about 18 s each), the other 58 took 61 s, and the 10 slowest files took 425 s.
- 177 affected files, none of them a browser one (the diff of spec 691), load 24 to 28: 5009 tests passed in 528 s,
  about 3 s each.

A limit of 150, a browser file counted as 12, admits at most 12 browser files or 150 others. Lint and types run before
the tests, inside the same command ceiling.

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
- `local-spark` is unchanged and runs beside the other jobs.
- `extras` (spec 531) is a fourth job: `uv sync --locked --group remote`, then `scripts/extras_check.py`, then `tests/unit` with the integrations the default sync leaves out installed. The check imports each requirement of `[project.optional-dependencies]` and fails with the name of each one that does not import; `databricks-feature-engineering` and `keyring`, which the job does not install, are named there as not checked, and a new requirement fails it until it is listed. A skip budget (`EXTRAS_SKIP_BUDGET`) is the second net: it fails the job when more tests skip than the budget allows. The budget is 33 and leaves out the skips whose reason is the missing Chromium (`checks` runs those tests and fails them without a browser); every other reason counts, a changed or unreadable one included. CI run 51416877079 on `main` measured 32 such skips beside 638 browser skips. It does not replace `checks`; coverage stays measured there. See [Compatibility](compatibility.md).

`tests/conftest.py` was already written for workers (one basetemp per pytest process, git isolation in each worker),
each browser harness binds its own ephemeral port, and `tests/contract/test_dist.py` builds into its own temporary
directory, so no test is pinned to one worker.

A test id never holds a clock, a random value or a path of the run: the workers collect separately, and xdist refuses
the whole suite when their names differ. Give a `parametrize` over such values fixed `ids`.
`tests/contract/test_parity_ids.py` collects the freshness parity file under two clocks; no test does that for the whole
suite, where one collection alone took 39.6 s (12733 tests).

### Measured

The limit comes from one run of 94 affected test files (the diff of spec 672), serial, on the 12-core worker host with
its load falling from 16 to 5, so not fully at rest: 2102 tests passed in 712 s. Its 36 browser files took 644 s (about
18 s each), the other 58 took 61 s, and the 10 slowest files took 425 s. A limit of 240, a browser file counted as 20,
admits at most 12 browser files or 240 others.

CI times come from `gh run view <id> --json jobs`.

| Run | `kernel` | `checks` | Test step | Wall clock | Passed / skipped |
| --- | --- | --- | --- | --- | --- |
| Before: main 48369535741 | 18:05:21–18:07:11 (110 s) | 18:07:13–18:14:42 (449 s), after `kernel` | 363 s, serial | 561 s | 10057 / 192 |
| After: PR #431 48380469971 | 18:59:32–19:01:18 (106 s) | 18:59:32–19:14:23 (891 s of the 900 s limit), beside `kernel` | 249 s, 4 workers | 892 s | 10072 / 192 |

The PR's run took longer overall, 892 s against 561 s. The cause is its `Install Playwright's Chromium` step, which
took 571 s against 15–22 s in earlier runs: apt fetched 36.0 MB at 64.6 kB/s from the runner's Ubuntu mirror. This
spec did not change that step. Without it, `checks` takes about 340 s. The change itself shortened the test step from
363 s to 249 s and removed the 110 s wait for `kernel`. No time limit was raised. Keeping the apt download off the
critical path is a follow-up spec. The PR's count is higher than main's because the branch carries main's later
commits and this spec's 4 contract tests.

Counts on one tree (`65d8a56f`), on one host with no other suite running, environment from `uv sync --locked` (the
default groups, as CI uses). The three runs ran one after another, and the commands differ only in `-n 4`:

| Run | Command | Passed | Skipped |
| --- | --- | --- | --- |
| Serial | `BRICKSMITH_REQUIRE_BROWSER=1 uv run pytest --random-order -p no:cacheprovider` | 10072 | 192 |
| Parallel, first | the same with `-n 4` | 10072 | 192 |
| Parallel, second | the same with `-n 4` | 10072 | 192 |

The counts are identical, and they match `scripts/verify_repo.sh` on the same tree and the PR's CI run. An earlier
round reported 10153/171 serial and 10157/171 parallel. Those runs used another tree, before main's later commits
were merged in and, for the serial run, before `tests/contract/test_ci_workflow.py` existed. They also used another
environment: the slot's virtualenv still held the `remote` group (Databricks Connect's pyspark, `databricks.bundles`,
mlflow), which `uv sync --locked` removes. Without those packages, the tests that import them skip instead of running.
That is why those runs show more passed and fewer skipped. Those figures are not evidence here.

### What stays slow, and why

- `local-spark` spends most of its time in `tests/unit/execution/test_task_queue_delta.py`: locally 190 s and 148 s
  for its two tests out of 490 s (`python3 scripts/local_spark_check.py --durations=30 <its files>`). They prove lease
  recovery across real worker processes on Delta; a shorter lease would risk the flake the queue exists to survive.
- The slowest tests of the main suite (`pytest --durations`) are `tests/contract/test_dist.py` (builds and installs the
  distributions), the MLflow model round trips in `tests/unit/mlops/` and the Docker PostgreSQL test. Under xdist they
  run beside the rest instead of in series.
- `verify_repo.sh` stays serial: on a shared host it runs beside other workers' gates, and parallel workers there
  would compete for the cores those gates use.
