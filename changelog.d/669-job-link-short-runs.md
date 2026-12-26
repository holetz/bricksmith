**Changed**: `#/jobs/<job_id>` opens one job in the portal, and a failure's notice, the jobs on Home and the search lead
to it. A job with more runs than are read counts as read whole when it has a timeout and the oldest run read is older
than the 24 hours plus that timeout, plus 48 hours unless its queue is off, so such a job no longer keeps Jobs
`unknown`. The screen names the jobs that a timeout would settle, and the summary of no failure says that an older run
repaired later is not covered.
