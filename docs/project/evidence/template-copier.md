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

## Not run

- Installing `bricksmith==0.1.0` from a release wheel into a rendered project: no 0.1.0
  artifact exists; rendered tests ran against the repository's environment.
- Deploying, running and cleaning up a rendered project on Databricks.
- Conflict detection on `copier update` beyond the clean-merge case.
