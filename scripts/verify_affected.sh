#!/bin/sh
# The worker gate: ruff, format and pyright in full, then pytest only on the test files the branch affects.
# It sits beside verify_repo.sh and never replaces it: the full suite stays the merge evidence (CI and verify_repo.sh).
# A selection this machine cannot finish in time runs only the tests of the changed files and exits CI_ONLY_EXIT:
# that is not a pass, the rest of the suite belongs to the pull request's CI.
# Every uncertain case is left to CI the same way and says why; the decision is printed on a "verify_affected:" line.
# BRICKSMITH_VERIFY_BASE picks the base ref (default origin/main); BRICKSMITH_VERIFY_FULL=1 forces the full suite.
set -eu
cd "$(dirname "$0")/.."
BASE="${BRICKSMITH_VERIFY_BASE:-origin/main}"

# The most test files one run takes, a browser test file (a "browser" folder) counted as BROWSER_FILE_WEIGHT of them
# and a file that starts the project's real launcher (scripts/launcher_tests.py) as LAUNCHER_FILE_WEIGHT of them.
# An agent's command is stopped at 600 s, so the tests have to end in under 8 minutes (480 s). Measured on this
# machine: the 12 slowest browser files of 36 took 438 s, and 177 files (one a browser one) took 528 s under load.
# The 3 slowest launcher files took 237 s in one run (load 37 to 17), and lint, types and the selector took 268 s
# before them (load 22 to 37). So 150 admits at most 12 browser files, 3 launcher files, or 150 others. See "Measured" in docs/project/worker-gate.md before raising.
MAX_TEST_FILES=150
BROWSER_FILE_WEIGHT=12
LAUNCHER_FILE_WEIGHT=50
# The exit status of "only CI can run this": lint, types and the changed files' tests passed, the rest did not run.
# pytest ends with 0 to 5 and the shell with 126 and above, so 20 is none of theirs.
CI_ONLY_EXIT=20

if [ "${BRICKSMITH_SKIP_BROWSER_TESTS:-}" = "1" ]; then
  echo "verify_affected: browser tests opted out (BRICKSMITH_SKIP_BROWSER_TESTS=1); they skip without Chromium." >&2
else
  uv run python -m tests.unit.browser_gate
  BRICKSMITH_REQUIRE_BROWSER=1
  export BRICKSMITH_REQUIRE_BROWSER
fi
uv run ruff check
uv run ruff format --check
uv run pyright

# Decide what pytest runs. Arguments: the file limit, a browser file's weight, a launcher file's weight, the base ref
# and why there is no report ("" when there is one).
# Line 1 is the mode (affected, ci, full or none), line 2 the reason, then one test file per line.
DECIDE='
import json, re, subprocess, sys
from functools import cache
from pathlib import Path, PurePosixPath

sys.dont_write_bytecode = True
sys.path.insert(0, "scripts")
import launcher_tests

limit, browser, launcher = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
base, failed = sys.argv[4], sys.argv[5]
launchers = launcher_tests.Launchers(Path("."))

@cache  # within() sizes the files it kept again for each next one
def cost(path):
    of_browser = browser if "browser" in PurePosixPath(path).parts[:-1] else 1
    return max(of_browser, launcher if launchers.starts(path) else 1)

def size(tests):
    return sum(map(cost, tests))

def within(tests):
    kept = []
    for path in tests:
        if size([*kept, path]) <= limit:
            kept.append(path)
    return kept

def done(mode, reason, tests=()):
    print(mode)
    print(reason)
    print("\n".join(tests))
    raise SystemExit

def is_test(path):
    name = PurePosixPath(path).name
    named = name.startswith("test_") or name.endswith("_test.py")
    return path.startswith("tests/") and path.endswith(".py") and named and Path(path).is_file()

def git(*args):
    found = subprocess.run(["git", *args, "-z"], capture_output=True, text=True, check=False)
    return None if found.returncode else [path for path in found.stdout.split("\0") if path]

def too_much(why, tests, changed, unread=False):
    # The tests of the changed files: the changed test files, and the selected tests that name a changed module.
    own = {path for path in changed if is_test(path)}
    patterns = []
    for path in changed:
        if not path.endswith(".py") or path.startswith("tests/"):
            continue
        parts = list(PurePosixPath(path.removeprefix("src/")).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        if len(parts) > 1:
            parent, leaf = re.escape(".".join(parts[:-1])), re.escape(parts[-1])
            patterns.append(rf"\b{parent}\.{leaf}\b|\bfrom {parent} import [^\n]*\b{leaf}\b")
    near = set(own)
    if patterns:
        wanted = re.compile("|".join(patterns))
        near |= {path for path in tests if is_test(path) and wanted.search(Path(path).read_text("utf-8", "replace"))}
    kept = within(sorted(own if size(near) > limit else near))
    ran = f"running {len(kept)} of {len(near)} test file(s) of the changed files" if near else "no test of the changed files"
    if unread:
        ran = "the changed files could not be read, so no test runs"
    done("ci", f"{why}: {ran}; the rest of the suite belongs to the pull request CI", kept)

def without_report(why):
    since = git("diff", "--name-only", "--no-renames", "--merge-base", base)
    untracked = git("ls-files", "--others", "--exclude-standard")
    unread = since is None or untracked is None
    too_much(why, [], (since or []) + (untracked or []), unread)

if failed:
    without_report(failed)
try:
    report = json.load(sys.stdin)
    tests = list(report["tests"])
    changed = list(report["changed"])
    everything = bool(report["everything"])
    reasons = list(report.get("reasons") or [])
except (ValueError, KeyError, TypeError):
    without_report("the selector output could not be read")
if everything:
    why = "the selector selected everything" + (" (" + str(reasons[0]) + ")" if reasons else "")
    too_much(why, tests, changed)
if not tests and any(str(path).endswith(".py") for path in changed):
    too_much("the selector returned no test for a changed Python file", tests, changed)
if not tests:
    done("none", "the diff changes no Python file and selects no test")
if size(tests) > limit:
    too_much(f"{len(tests)} affected test files count as {size(tests)}, more than {limit}", tests, changed)
done("affected", str(len(tests)) + " affected test files", tests)
'
if [ "${BRICKSMITH_VERIFY_FULL:-}" = "1" ]; then
  decision="full
forced by BRICKSMITH_VERIFY_FULL=1"
elif report=$(uv run bricksmith tasks affected --base "$BASE" --json); then
  decision=$(printf '%s\n' "$report" | python3 -c "$DECIDE" "$MAX_TEST_FILES" "$BROWSER_FILE_WEIGHT" "$LAUNCHER_FILE_WEIGHT" "$BASE" "")
else
  decision=$(python3 -c "$DECIDE" "$MAX_TEST_FILES" "$BROWSER_FILE_WEIGHT" "$LAUNCHER_FILE_WEIGHT" "$BASE" "the selector failed against $BASE")
fi
mode=$(printf '%s\n' "$decision" | sed -n 1p)
reason=$(printf '%s\n' "$decision" | sed -n 2p)
tests=$(printf '%s\n' "$decision" | sed '1,2d')

# One test path per line: split on newlines only, with no globbing, so a path with a space stays one argument.
run_tests() {
  set -f
  IFS='
'
  # shellcheck disable=SC2086
  uv run pytest $tests
  unset IFS
  set +f
}

echo "verify_affected: pytest mode=$mode against $BASE — $reason" >&2
case "$mode" in
  affected)
    run_tests
    echo "verify_affected: pytest ran the affected test files only; this is not the merge evidence (CI and scripts/verify_repo.sh run the whole suite)." >&2
    ;;
  ci)
    # With no file, pytest would run the whole suite: the very thing this mode does not do.
    if [ -n "$tests" ]; then
      run_tests
    fi
    echo "verify_affected: not a pass (exit $CI_ONLY_EXIT): push and read the pull request CI." >&2
    exit "$CI_ONLY_EXIT"
    ;;
  none)
    echo "verify_affected: pytest skipped; lint and types ran in full. Not the merge evidence (CI and scripts/verify_repo.sh run the whole suite)." >&2
    ;;
  full)
    uv run pytest
    echo "verify_affected: pytest ran the full suite." >&2
    ;;
  *)
    echo "verify_affected: the decision could not be read; no test ran." >&2
    exit 1
    ;;
esac
