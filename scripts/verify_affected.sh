#!/bin/sh
# The worker gate: ruff, format and pyright in full, then pytest only on the test files the branch affects.
# It sits beside verify_repo.sh and never replaces it: the full suite stays the merge evidence (CI and verify_repo.sh).
# Every uncertain case runs the full suite and says why; the decision is printed on a "verify_affected:" line.
# BRICKSMITH_VERIFY_BASE picks the base ref (default origin/main); BRICKSMITH_VERIFY_FULL=1 forces the full suite.
set -eu
cd "$(dirname "$0")/.."
BASE="${BRICKSMITH_VERIFY_BASE:-origin/main}"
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

# Decide what pytest runs: line 1 is the mode (affected, full or none), line 2 the reason, then one test file per line.
DECIDE='
import json, sys

def done(mode, reason, tests=()):
    print(mode)
    print(reason)
    print("\n".join(tests))
    raise SystemExit

try:
    report = json.load(sys.stdin)
    tests = list(report["tests"])
    changed = list(report["changed"])
    everything = bool(report["everything"])
    reasons = list(report.get("reasons") or [])
except (ValueError, KeyError, TypeError):
    done("full", "the selector output could not be read")
if everything:
    done("full", "the selector selected everything" + (" (" + str(reasons[0]) + ")" if reasons else ""))
if not tests and any(str(path).endswith(".py") for path in changed):
    done("full", "the selector returned no test for a changed Python file")
if not tests:
    done("none", "the diff changes no Python file and selects no test")
done("affected", str(len(tests)) + " affected test files", tests)
'
if [ "${BRICKSMITH_VERIFY_FULL:-}" = "1" ]; then
  mode=full
  reason="forced by BRICKSMITH_VERIFY_FULL=1"
  tests=""
elif report=$(uv run bricksmith tasks affected --base "$BASE" --json); then
  decision=$(printf '%s\n' "$report" | python3 -c "$DECIDE")
  mode=$(printf '%s\n' "$decision" | sed -n 1p)
  reason=$(printf '%s\n' "$decision" | sed -n 2p)
  tests=$(printf '%s\n' "$decision" | sed '1,2d')
else
  mode=full
  reason="the selector failed against $BASE"
  tests=""
fi

echo "verify_affected: pytest mode=$mode against $BASE — $reason" >&2
case "$mode" in
  affected)
    # shellcheck disable=SC2086 # one test path per line, none holds a space
    uv run pytest $tests
    echo "verify_affected: pytest ran the affected test files only; this is not the merge evidence (CI and scripts/verify_repo.sh run the whole suite)." >&2
    ;;
  none)
    echo "verify_affected: pytest skipped; lint and types ran in full. Not the merge evidence (CI and scripts/verify_repo.sh run the whole suite)." >&2
    ;;
  *)
    uv run pytest
    echo "verify_affected: pytest ran the full suite." >&2
    ;;
esac
