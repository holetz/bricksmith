#!/bin/sh
# One-time setup of a bricksmith clone: hooks, environment, the browser the gate requires and the private
# denylist check. Chromium's headless shell goes to Playwright's own cache (~/.cache/ms-playwright, or
# PLAYWRIGHT_BROWSERS_PATH when set), never into the repository.
set -eu
cd "$(dirname "$0")/.."
git config core.hooksPath .githooks
uv sync --locked
uv run playwright install --only-shell chromium
denylist="${BRICKSMITH_DENYLIST_FILE:-$HOME/.config/bricksmith/denylist.txt}"
if [ ! -f "$denylist" ]; then
  echo "setup: no denylist at $denylist — commits will be refused until you create one." >&2
  exit 1
fi
echo "setup: hooks active, environment synced, Chromium installed, denylist found."
