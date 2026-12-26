---
type: tutorial
title: "Python tooling"
description: "How the project is installed and checked with uv, ruff, pyright and pytest, and how optional extras keep the library light."
resource: "pyproject.toml, scripts/verify_repo.sh"
timestamp: "2026-12-25T20:45:00-03:00"
audience: both
authority: current
---

# 1. Python tooling

A bricksmith project is an ordinary Python project. Four tools do all the work, and every one of them runs on
your laptop without a Databricks workspace.

| Tool | Job |
|---|---|
| [uv](https://docs.astral.sh/uv/) | creates the virtual environment, installs the locked dependencies and runs commands inside it |
| [ruff](https://docs.astral.sh/ruff/) | lints and formats the code |
| [pyright](https://microsoft.github.io/pyright/) | checks types |
| [pytest](https://docs.pytest.org/) | runs the tests |

## Install

From a clone of this repository:

```bash
uv sync                    # .venv from pyproject.toml and uv.lock
uv run bricksmith --help   # the command line, from the project environment
```

`uv run` runs a command inside the project environment, so you never activate a virtual environment by hand.
`uv.lock` pins every version, so two machines that run `uv sync` get the same packages.

## Check the code

```bash
uv run ruff check          # lint
uv run ruff format         # format in place (--check only reports)
uv run pyright             # types
uv run pytest              # tests
```

The settings live in `pyproject.toml` under `[tool.ruff]`, `[tool.pyright]` and `[tool.pytest.ini_options]`.
This repository chains the four into one gate, `scripts/verify_repo.sh`; a project rendered from the
[template](../how-to/template.md) gets the same commands.

Before any of the four, the gate brings the environment to the lock with `uv sync --locked`, so a package left over from
an earlier run cannot decide the result: what the lock does not list for the default groups is removed, the optional
`remote` group included. `BRICKSMITH_VERIFY_REMOTE=1` syncs that group too; any value other than `1`, `0` or empty fails
the gate. A lock that does not match `pyproject.toml` fails it before any test, with uv's message.

The gate also requires Playwright's Chromium, because the offline browser tests would otherwise skip in silence.
`scripts/setup.sh` installs it once with `uv run playwright install --only-shell chromium`, into Playwright's own cache
(`~/.cache/ms-playwright`, or `PLAYWRIGHT_BROWSERS_PATH`), never into the repository. Without it the gate stops at once
and names that command. `BRICKSMITH_SKIP_BROWSER_TESTS=1 scripts/verify_repo.sh` is the explicit opt-out: the gate says
the browser tests are opted out and they skip. A plain `uv run pytest` still skips them with the reason.

The packaging tests install the built bricksmith artifacts without storing them in uv's cache. Copies left there by
earlier runs of the gate are yours to remove, with `uv cache clean bricksmith`; no script deletes from your cache.
The command removes every bricksmith entry and keeps the dependencies.

## Extras keep the import light

`import bricksmith` loads no Spark, SDK or MLflow. Integrations that need a heavy third-party package are
optional extras of the one distribution, installed only where they are used:

```bash
uv sync --extra spark      # Databricks Connect, for remote Spark (next lesson)
uv sync --extra sdk        # the Databricks SDK, for workspace calls
uv sync --extra bundle     # databricks-bundles, for bundle resources from Python
```

The full list is `[project.optional-dependencies]` in `pyproject.toml`. A command that needs a missing extra
stops with exit code 3 and names the extra to install.

Package `__init__.py` files inside `src/bricksmith` re-export lazily: they list their names for pyright under
`if TYPE_CHECKING:` and load the defining submodule only when a name is first used, through
`bricksmith._lazy.lazy_exports`. Code inside the library imports a name from the submodule that defines it,
not from its package, so importing one module does not load its siblings, and
`bricksmith tasks affected` selects only the tests that reach the change.
`tests/unit/test_public_names.py` pins every package's `__all__` and the module that defines each name; a
new public name updates `tests/unit/public_names.json` in the same change.

## Try it on an example

The repository ships example projects under `examples/`. Discovery reads task files without importing them,
so listing the tasks needs no extra and no workspace:

```bash
uv run bricksmith tasks list --project examples/shared_schema
```

Each line is one task: its id (`catalog.schema.name`), its kind, its class and its outputs.

Next: [Databricks Connect is not a deploy](databricks-connect.md)
