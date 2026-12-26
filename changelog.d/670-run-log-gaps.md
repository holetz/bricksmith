**Fixed**: a queue worker logs a `task_finished` for each task it blocks, exhausts, gives up as lost or ends by the time
limit, once the store confirms its write, so the Runs screen shows what a failure stopped in a queued run. A run log
whose first launcher cycle is above 1 reads as one that lost its start, a saved plan or a run log that cannot be opened is
no longer taken for a missing one, and a start or a number of attempts that is not known says why. See
[Jobs and runs](docs/how-to/jobs-and-runs.md#the-runs-screen).
