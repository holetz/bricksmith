`bricksmith.portal.work` reads and acts on a project's quenching spec store through its `management/v1` contract:
a `WorkSource` protocol (specs, epics with waves and `after` edges, schedule, what waits for a person, activity,
capture, approve, rank and note), a `QuenchingCliSource` that runs the project's own launcher with `--json` under a
timeout and output cap and keeps the CLI's refusal codes (a stale write is a conflict), and a read-only
`GitStoreSource` fallback over the store branch whose stages are marked as derived. A rank write changes only the
priority level, never the stage.
