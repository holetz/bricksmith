#!/bin/sh
# The repository gate: the AGENTS.md checks in order, exiting with the status of the first failure.
# The browser tests must run here: a missing Chromium fails the gate (scripts/setup.sh installs it) unless
# BRICKSMITH_SKIP_BROWSER_TESTS=1 opts out explicitly, which the gate announces.
set -eu
cd "$(dirname "$0")/.."
if [ "${BRICKSMITH_SKIP_BROWSER_TESTS:-}" = "1" ]; then
  echo "verify_repo: browser tests opted out (BRICKSMITH_SKIP_BROWSER_TESTS=1); they skip without Chromium." >&2
else
  uv run python -m tests.unit.browser_gate
  BRICKSMITH_REQUIRE_BROWSER=1
  export BRICKSMITH_REQUIRE_BROWSER
fi
uv run ruff check
uv run ruff format --check
uv run pyright
uv run pytest
