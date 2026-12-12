# `project/` — the manual for this repository

How this repository is developed, tested, planned and delivered (`type: project`).

## Sections

* [evidence/](evidence/index.md) — remote test evidence

## Pages

* [Capability review for the bricksmith development epic](capability-review.md) — Generic capability review that scoped the bricksmith development epic.
* [Second capability review: pains, staging and the way back](capability-review-2.md) — Second generic capability review, adding requirements derived from observed limitations, a fit verdict per front and proposed epics.
* [Compatibility: the tested dependency ranges](compatibility.md) — The lower bounds every extra declares, how each floor was obtained and proved, and the checks that keep them honest: the lowest-direct run, doctor check DR009 and the CI extras job.
* [Configure Databricks test environments](databricks-tests.md) — How this repository configures its free and corporate Databricks test environments.
* [Library, project template and Claude Code plugin](delivery-contracts.md) — Contracts between the Python library, the copier project template and the Claude Code plugin.
* [Releasing the library](release.md) — The release sequence of the bricksmith library, which steps the scripts/release.py rehearsal covers and which stay the human's.
* [The worker gate and pytest-xdist](worker-gate.md) — The affected-tests gate a worker runs before opening a pull request, and the CI suite split over pytest-xdist workers with its measured proof.
* [Specification workflow](spec-workflow.md) — How specifications, epics, tasks and handoffs are kept on the quenching git branch.
* [Canonical specification navigation](specifications.md) — Navigation to the canonical specifications on the quenching branch.
* [Canonical specification storage migration](specs-migration.md) — Provenance of the migration of planning documents to the quenching git specification store.
