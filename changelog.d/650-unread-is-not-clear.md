**Fixed**: The tray, the bell, Home and Sessions no longer show an all clear for something that was not read. The tray
has a state, an icon and words for *not known*. The bell, its badge, Home and its footer say the same thing, name a
panel that could not be read or was read in part, and write its count as *at least* (`partial` in `/api/panels` and
`/api/summary`). Sessions says when git could not list the worktrees. **Read again** also reaches the specs behind Tasks
and Portfolio and the tables behind Stability and Model monitoring, and on Costs one press reads the billing tables
once. A panel that is not set up (`unset`) no longer changes the state of the tray, which says *nothing is set up* when
none is (`set_up`). Runs and Agent sessions, which need no configuration, count only once the project has a run or a
session. A setting with a wrong value is *not known* with the reason, never *not set up* or fine, also when another one
is missing: `[portal.monitoring]`, `[portal.genie]`, `[portal.sessions]`, `[portal.bi]`, the files of
`[portal.quality]`, the budgets behind Costs and a `profile` this machine does not have. A panel of your own drops what
it keeps in `renew(ctx)`. See [Read outcomes](docs/standards/design/read-outcomes.md).
