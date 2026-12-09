# AGENTS.md — bricksmith

Language: en

bricksmith is a Python framework and project template for Databricks data projects, shipped as
one library under `src/bricksmith`. The [README](README.md) has the map; the
[roadmap](docs/vision/roadmap.md) summarizes delivery waves and
[Epic 0001](https://github.com/holetz/bricksmith/blob/quenching/specs/5.md) owns tasks and acceptance.

## Operate the repo

```bash
scripts/setup.sh                      # once per clone: hooks, uv sync, denylist check
uv run ruff check && uv run ruff format
uv run pyright
uv run pytest
scripts/verify_repo.sh                # the full gate in one command (ruff check, format --check, pyright, pytest)
```

## Ground rules

- **English everywhere**: code, docs, skills, commit messages, specs.
- **Nothing organization-specific enters the repo.** The leak gate blocks commits and pushes that
  match its patterns. Never bypass it (`--no-verify`); when it fires, remove the content instead
  of weakening a pattern.
- **Independent development**: implement the generic epic and public contracts, never the
  private reference review or a translation of it; copy nothing from it. Rules in
  [delivery contracts](docs/project/delivery-contracts.md#independent-implementation-handoff);
  see [decision 0010](docs/decisions/0010-behavior-derived-independent-development.md).
- **One library**: one distribution, version and release. Internal modules organize related code;
  they do not impose separate products or a fixed dependency direction between capabilities.
- **Shared task scopes**: data, MLOps and monitoring tasks use the same discovery, dependency
  graph and runner. A dedicated catalog, schema or folder is a project choice, never a requirement
  inferred from task type. See [decision 0009](docs/decisions/0009-one-library-shared-task-scopes.md).
- **Lightweight imports**: keep the root import light and load heavy integrations only where
  used. Optional external dependencies may use extras within the same distribution.
- **Three delivery surfaces**: one Python library, an updatable Copier template and an optional
  Claude Code plugin using public API/CLI contracts. See
  [delivery contracts](docs/project/delivery-contracts.md).
- **Free-first tests**: `.env` can register free and corporate profiles, but execution selects one
  explicit context; never rely on `DEFAULT` or switch workspaces after a failure. Corporate proof
  supplements unavailable free features. See [test setup](docs/project/databricks-tests.md).
- **No generated YAML**: bundle resources come from Python — read
  [decision 0002](docs/decisions/0002-native-python-bundle-resources.md) before changing that.
- Read [docs/decisions/](docs/decisions/index.md) before changing direction; record new decisions.

## Where knowledge lives

Durable knowledge lives in the OKF bundle at [docs/](docs/index.md), not in this file:
[how-to](docs/how-to/index.md) guides, [decisions](docs/decisions/index.md) (append-only ADRs),
[project](docs/project/index.md) manual and [vision](docs/vision/index.md) direction. Use the
`quenching-knowledge` skill to add, move or normalize docs so the listings stay in sync.

## Specifications and quenching

- Specs live only on the `quenching` git branch (`backend: git`, no issue cards); read and update
  them with `cq specs`, never as files on a work branch. See [spec workflow](docs/project/spec-workflow.md).
- Configuration: [`.agents/quenching.json`](.agents/quenching.json); launcher `.agents/quenching/bin/cq`.
  Files written by `cq deploy --write` are never edited by hand ([spec workflow](docs/project/spec-workflow.md#generated-files-and-hooks)).
- Hooks: `main` and `quenching` are protected; worktrees come only from `cq git worktree acquire`.
