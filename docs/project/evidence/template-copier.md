---
type: project
title: "Project template evidence: local copier run"
description: "Local render and update evidence for the static copier template, with the proof that was not run."
resource: "tests/unit/template/**"
timestamp: "2026-12-05T23:30:00-03:00"
audience: both
authority: current
---

# Project template evidence: local copier run

- Date: 2026-12-05
- Environment: local checkout only; no Databricks workspace, no network service of the project
- Versions: copier 9.19.1 (run through `uvx --from copier`), Python 3.12, git

## Command and result

`PATH=<dir with a copier shim for uvx> uv run pytest tests/unit/template -q -p no:randomly`
-> 14 passed (about 17 s): nine static checks and five copier checks.

The copier checks render each of the four answer combinations (`shared`/`dedicated` by
`none`/`claude`) twice and compare the files byte for byte (except the answers file), assert that
`.env` is never rendered and `CLAUDE.md` exists only for `claude`, and run the rendered
project's own offline tests (task discovery and `registry check`) with the repository's
environment. A separate check renders a project, edits a task, creates a local `.env`, tags a
second template version, runs `copier update --vcs-ref <tag>` and asserts that the task edit and
`.env` survive while the template change arrives.

`copier` is in the development dependency group, so `uv sync` installs it and
`scripts/verify_repo.sh` and CI run all 14 tests. Without `copier` on `PATH` (an environment
lacking the development group) the same command gives 9 passed and 5 skipped, which means the
render/update proof did not run.

## Install and deploy of a rendered project (2026-12-11, spec 534)

Environment: Linux, Python 3.12, copier from the development group, `uv`, Databricks CLI; the
selected Free profile (explicit, never `DEFAULT`). Host and identity are not recorded.

| Scenario | Command | State |
|---|---|---|
| Template pin equals the library version | `uv run pytest tests/unit/template -q` | passed |
| Render, install the built wheel into the rendered project, `tasks list`, `run plan`, `bundle validate` and the bundle resources, all without a workspace | `uv run pytest tests/contract/test_template_install.py -q` | passed |
| Deploy the rendered project, run its job once, destroy it | `BRICKSMITH_RUN_REMOTE_TESTS=true uv run --group remote pytest tests/remote/test_template_deploy.py -q -rs` | **not run**: the render, install, `bundle plan` and file upload succeeded and the schema was created, then the platform refused `jobs/create` with 403 `PERMISSION_DENIED` ("Organization ... has been cancelled or is not active yet"). The test skips with that reason; teardown ran and no schema was left. |

The deploy and run scenario stays open until the same command is rerun on a workspace whose
organization is active. The refusal is the workspace's state, not a defect found in the template.

## Not run

- Running the rendered project's job on Databricks (see the table above).
- Conflict detection on `copier update` beyond the clean-merge case.
