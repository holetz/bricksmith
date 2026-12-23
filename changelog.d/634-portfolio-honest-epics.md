**Fixed**: Portfolio, Gantt and Tasks no longer call an epic on track when its target or its dates have passed, or when
they could not be read. The three screens share one verdict, judged against today, and the schedule now covers every
open spec, so a spec without a date is counted. Without the launcher the portal reads blocked tasks and decisions from
the store branch and says that dates are not read. An unreadable epic makes the Portfolio `unknown`. A spec section that
could not be read says so in its place, with **Read again**, and that answer is not cached. Figures kept after a failed
refresh say that they are old.
