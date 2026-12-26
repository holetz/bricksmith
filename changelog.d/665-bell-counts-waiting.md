**Changed**: The bell, the navigation badges and `waiting` in `/api/panels` and `/api/summary` count only what a person
can act on. A notice about something not read stays in the bell's menu and in Home's queue, marked *not read*, and with
only such notices the bell and the badge show `?`. Tasks leaves epics out of its summary, its inbox and its Decision
queue, as its board does, so an epic that waits for an approval is no longer listed there. The footer of Home shows the
heaviest state among the panels; it is `unknown` while a panel has not answered or when no panel of the project is set
up, and never `ok` over something not wholly read. `bricksmith portal panels` writes no number for a count it does not
know.
