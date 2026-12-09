---
type: project
title: "The worker gate and pytest-xdist"
description: "The affected-tests gate a worker runs before opening a pull request, and the assessment of parallelising the suite with pytest-xdist."
resource: "scripts/verify_affected.sh, tests/contract/test_verify_affected.py"
timestamp: "2026-12-09T14:00:00-03:00"
audience: both
authority: current
---

# The worker gate and pytest-xdist

`scripts/verify_affected.sh` is the fast gate a worker runs while building. It sits beside
`scripts/verify_repo.sh` and never replaces it: the full suite, run by CI and by `verify_repo.sh`, stays the merge
evidence. CI is unchanged.

## What it runs

1. The browser gate, exactly as `verify_repo.sh` (`BRICKSMITH_SKIP_BROWSER_TESTS=1` is the same opt-out).
2. `ruff check`, `ruff format --check` and `pyright`, always in full.
3. `bricksmith tasks affected --base origin/main --json`, then pytest on the test files it selects.

It prints one line, `verify_affected: pytest mode=<mode> against <base> — <reason>`, saying what it chose and why.

| Situation | Mode | Pytest runs |
| --- | --- | --- |
| The selector lists tests | `affected` | those files only |
| The selector selects everything (a `pyproject.toml`, `conftest.py` or unknown path changed, or a changed module reaches the root conftest by an ordinary import or a conftest with a hook that uses a changed module; a conftest below a tests root selects only its own directory, and a hook that uses no changed module does not widen it) | `full` | the whole suite |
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

## Can pytest-xdist parallelise the suite?

**Assessment: probably yes, not proven for the whole suite, and not switched on.** `pytest-xdist` is not a dependency.

For:

- `tests/conftest.py` is already written for it: each pytest process takes its own basetemp, workers receive one from the controller and never prune another's directory, and git isolation runs in every worker's session start.
- A probe over `tests/unit/monitor`, `tests/unit/tasks` and `tests/contract` (1214 passed, 18 skipped) gave the same outcome serial and parallel: `uv run --with pytest-xdist pytest tests/unit/monitor tests/unit/tasks tests/contract -q` took 92 s; the same with `-n 4` took 52 s (1.8×) on a 12-core, 31 GB host.

Against, or unproven:

- The probe did not cover the browser tests (`tests/unit/portal/browser/`: one Chromium and a local server per worker), the JVM kernel tests (the session-scoped `spark` fixture starts one Spark session per worker, so memory grows with workers) or `tests/contract/test_dist.py` (builds and installs distributions, the test that timed out when four full suites shared one host).
- `pytest-random-order` is installed; an order-dependent test would show only under a parallel split, and the speed-up of another run would not tell.
- Several workers on a host that already runs other gates compete for the same cores; the flakes the load causes are not removed by xdist.

Recommendation: a follow-up spec adds `pytest-xdist` as a development dependency, runs the full suite twice with `-n 4` and once serial, and requires identical pass and skip counts, with the browser and dist tests either proven safe or pinned to one worker (`--dist loadgroup`). Until then CI and `verify_repo.sh` stay serial.
