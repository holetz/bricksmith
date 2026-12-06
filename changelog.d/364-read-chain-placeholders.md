Target name prefixes accept `{workitem}` and `{variant}` beside `{user}` and `{branch}` (read from
`BRICKSMITH_WORKITEM` and `BRICKSMITH_VARIANT`), so a read fallback chain of three levels resolves per work item and
variant in the plan, offline, with the level each input is read from shown in the plan.
