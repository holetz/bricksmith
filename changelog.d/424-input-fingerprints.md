**Input fingerprints** record what a queued run's external inputs looked like when it opened:
`freeze_plan(..., fingerprints=FingerprintRecorder(SparkFingerprintSource(spark), FileFingerprintStore(dir)))` keeps each
input's newest Delta data commit, its partition row counts where cheap, and the plan, in `<dir>/<run id>.json`.
`bricksmith run stale RUN_ID` compares them with the current state and lists the rewritten inputs and only the tasks,
periods and segments that depend on them (exit 4 when something is stale); `--out FILE` writes a reviewable rerun plan
that `run apply --plan FILE --authorize OBJECT:OP` accepts. Nothing reruns automatically.
