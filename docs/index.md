---
okf_version: "0.2"
---

# `docs/` — bricksmith knowledge bundle

The documentation of bricksmith, kept as an Open Knowledge Format (OKF v0.2) bundle. Each home has
a fixed name and a single purpose. Folder names and frontmatter keys are canonical English
kebab-case.

## Homes

* [tutorials/](tutorials/index.md) — the learning path for newcomers: five ordered lessons from Python tooling to job tasks
* [how-to/](how-to/index.md) — user guides: how to do a task with bricksmith
* [decisions/](decisions/index.md) — architecture decision records: why a contract is the way it is
* [project/](project/index.md) — the manual for this repository: development, tests, specifications, delivery and evidence
* [vision/](vision/index.md) — direction, delivery waves and the product record
* [platform/](platform/index.md) — the platform knowledge store: Databricks release-feed entries kept as dated records with monthly digests, synced by `bricksmith platform sync`
* [glossary.md](glossary.md) — bricksmith terms, each linked to the how-to that explains it
* [standards/](standards/index.md) — standards the project follows: the design source and its production rules

## Boundaries

- `tutorials/` teaches a newcomer in a fixed order; `how-to/` serves a bricksmith user with a goal; `project/` serves a contributor to this repository.
- `decisions/` keeps the history behind a rule; it is append-only.
- Specifications, epics and tasks live on the `quenching` git branch (`cq specs`), outside this
  bundle — see [project/specifications.md](project/specifications.md).
