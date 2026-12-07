A queue preflight refuses to open a durable queue whose declared output schemas diverge from existing tables or whose
external connections the run identity cannot use: `freeze_plan(..., preflight=QueuePreflight(...))` checks metadata
only, before any row is written, and a resume does not repeat it. `bricksmith run preflight` runs the same checks
beforehand. See [The preflight before a queue opens](docs/how-to/running.md#the-preflight-before-a-queue-opens).
