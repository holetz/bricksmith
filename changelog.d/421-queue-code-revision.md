A durable queue now records the code revision it opened with (`freeze_plan(revision=...)`, a `revision` column added to
older Delta queue tables), and `run_worker(revision_policy=RevisionPolicy(...))` decides what a worker on another
revision does: `refuse` (the default) claims nothing, `adopt-if-compatible` runs the frozen tasks with the new code when
every frozen task and its dependencies are unchanged, and `pin` runs them from the opening revision's artifact through a
resolver you supply. Each worker logs its decision and returns it on `WorkerSummary.revision`. See
[Code revisions and deploys during a run](docs/how-to/running.md#code-revisions-and-deploys-during-a-run).
