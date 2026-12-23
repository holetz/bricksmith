**Fixed**: the portal's one-line panel summaries say what their screens say. *Runs* counts the tasks that ran, never a
blocked or skipped one as done; *Portfolio* reads *Past target* from an epic's own end too; *Quality* says deliveries are
not measured without a milestones file; *Costs* says a money limit with nothing priced is not measured and shows no zero
for unpriced money; *BI* names the models whose refresh history could not be read and puts them in the inbox; the
monitoring panels read `ok` only from a green light. *Costs*, *BI*, *Models* and the monitoring panels can now be
`unknown` where they read `ok`. `bricksmith.ops.trace.progress` also returns `skipped` and `not-run`
(`docs/how-to/portal.md`, `docs/how-to/portal-bi.md`, `docs/how-to/costs.md`, `docs/how-to/jobs-and-runs.md`).
