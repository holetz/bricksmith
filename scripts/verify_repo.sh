#!/bin/sh
# The repository gate: the AGENTS.md checks in order, exiting with the status of the first failure.
set -eu
cd "$(dirname "$0")/.."
uv run ruff check
uv run ruff format --check
uv run pyright
uv run pytest
