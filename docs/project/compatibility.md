---
type: project
title: "Compatibility: the tested dependency ranges"
description: "The lower bounds every extra declares, how each floor was obtained and proved, and the checks that keep them honest: the lowest-direct run, doctor check DR009 and the CI extras job."
resource: "pyproject.toml, scripts/lowest_check.py, src/bricksmith/doctor.py, .github/workflows/ci.yml"
timestamp: "2026-12-26T01:00:00-03:00"
audience: both
authority: current
---

# Compatibility: the tested dependency ranges

Every optional dependency in `[project.optional-dependencies]` carries a lower bound, and the `spark` extra
and the `remote` group share the Databricks Connect ceiling while the group asks a higher floor
(`tests/contract/test_package.py`). Root `dependencies` stay empty.

## The ranges

| Package | Range | Extras / group | How the floor was obtained |
| --- | --- | --- | --- |
| `databricks-connect` | `>=17.3,<20` | `spark` | the range the `remote` group declared; not searched |
| `databricks-connect` | `>=18.3.9,<20` | `remote` | the release the lock held; see [the lock's floor](#the-locks-databricks-connect-floor) |
| `databricks-sdk` | `>=0.171` | `sdk`, `app`, `ai`, `genie`, `portal`, `mcp`, `remote` | locked minor; floor not searched |
| `databricks-bundles` | `>=1.28` | `bundle`, `remote` | declared before this page; not searched |
| `mlflow` | `>=3.18` | `mlops`, `remote` | locked minor; floor not searched |
| `scikit-learn` | `>=1.9` | `mlops`, `remote` | locked minor; floor not searched |
| `databricks-feature-engineering` | `>=0.18` | `features` | locked minor; floor not searched |
| `numpy` | `>=2.5` | `feature-engines`, `glm` | locked minor; floor not searched |
| `pyarrow` | `>=24` | `feature-engines` | locked minor; floor not searched |
| `fastapi` | `>=0.143` | `app`, `portal` | locked minor; floor not searched |
| `uvicorn` | `>=0.54` | `app`, `portal` | locked minor; floor not searched |
| `keyring` | `>=25.7` | `keyring` | locked minor; floor not searched |
| `psycopg[binary]`, `psycopg-pool`, `jsonschema` | `>=3.3.6`, `>=3.2`, `>=4` | `postgres`, `report-files` | declared before this page; not searched |

"Floor not searched" means the floor is the minor version in `uv.lock` when the ranges were introduced: the
unit suite passes there, and no older release was tried. Lowering a floor needs a run of the proof below.

## The lock's Databricks Connect floor

`uv.lock` serves the `remote` group, and that group asks `databricks-connect>=18.3.9`. Release 18.3.9 declares
`pandas<3` and `pyarrow<25`, while 18.0.0 declares no ceiling (package metadata on PyPI, read on 2026-12-25), so
without the floor a lock update takes pandas 3 by downgrading Connect. The floor holds the lock below both. It does
not reach users: the `spark` extra keeps its range. Drop it once the newest Databricks Connect release allows
pandas 3 and pyarrow 25 or newer.

## How the floors are proved

- `python3 scripts/lowest_check.py` (`just lowest-check`) installs every extra and the `remote` group as direct
  requirements at the lowest version their ranges admit (`uv --resolution lowest-direct`; where both declare a
  package, the extra's range), in an isolated
  environment with the test tools at floors of their own, and runs `tests/unit`. Result on 2026-12-11: 9873
  passed and 203 skipped (the local-Spark and browser tests skip there); the only failures were the template tests
  until the test tools `copier`, `ruff` and `pyright` got the floors the lock carries, after which
  `tests/unit/template` passed (26) and the Docker PostgreSQL tests passed alone (they timed out under the full
  run's load).
- `bricksmith doctor` check `DR009` compares each installed integration with the range its extra declares, read
  from the installed distribution's metadata. See [the doctor page](../how-to/doctor.md).
- The CI `extras` job syncs `--group remote`, imports each integration it installed from the extras
  (`scripts/extras_check.py`) and runs `tests/unit` with them, under a skip budget that leaves out the
  missing-Chromium skips. See [the worker gate](worker-gate.md).
