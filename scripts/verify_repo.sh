#!/bin/sh
# The repository gate: the AGENTS.md checks in order, exiting with the status of the first failure.
# The browser tests must run here: a missing Chromium fails the gate (scripts/setup.sh installs it) unless
# BRICKSMITH_SKIP_BROWSER_TESTS=1 opts out explicitly, which the gate announces.
# Before any check the environment is synced to uv.lock, exactly, which removes what the optional `remote` group left
# behind: the gate tests what the CI job `checks` tests. BRICKSMITH_VERIFY_REMOTE=1 syncs `--group remote` too, as the
# CI job `extras` does; unset, empty or 0 leaves it out and any other value fails the gate. A failed sync (a lock that
# does not match pyproject.toml, a package neither cached nor reachable) fails the gate with uv's message, before any
# test.
set -eu
cd "$(dirname "$0")/.."
case "${BRICKSMITH_VERIFY_REMOTE:-}" in
  "" | 0)
    echo "verify_repo: syncing the locked environment without the remote group (BRICKSMITH_VERIFY_REMOTE=1 adds it)." >&2
    uv sync --locked
    ;;
  1)
    echo "verify_repo: syncing the locked environment with the remote group (BRICKSMITH_VERIFY_REMOTE=1)." >&2
    uv sync --locked --group remote
    ;;
  *)
    echo "verify_repo: BRICKSMITH_VERIFY_REMOTE must be 1, 0, empty or unset." >&2
    exit 2
    ;;
esac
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
