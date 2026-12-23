The skip budget of the `extras` CI job now leaves out the skips caused by the missing Chromium and drops from 220 to 40,
so adding browser tests no longer fails the job and a silently skipped integration is noticed sooner.
