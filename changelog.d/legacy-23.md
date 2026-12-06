Parallel stability and model monitoring tasks that share a scope no longer replace dashboard views each other reads: a
run leaves a view that already carries the current definition (view property `bricksmith.definition`) untouched, and
retries a view or serving statement that meets a view mid-replacement.
