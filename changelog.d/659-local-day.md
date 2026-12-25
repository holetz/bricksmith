Tasks and Portfolio count days in the local day of the machine, as the launcher that writes the specs does: a spec
created today is no longer one day old in the evening of a zone behind UTC, an approval made then no longer carries
tomorrow's date, an epic is past its target only when the local day is, and a delivery falls on the local day it was
closed. The board reads `cq specs list --full`, so a card also shows the tags and the assignee that the spec declares,
and you can filter the board by tag or person, group it by person and filter the Portfolio by tag (the Gantt's read
takes `tag` too). See [the portal how-to](docs/how-to/portal.md#steer-the-specs-from-the-tasks-panel).
