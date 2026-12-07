`bricksmith bundle genie-propose` turns triaged Genie feedback into proposed changes to a declared agent: a corrected
SQL becomes a new benchmark (and an example query when the triage class is about the source, grain, filter or join),
and a proposed instruction line is appended. It reads the portal's triage log or rows of the shared `feedback` usage
table, previews by default and edits the declaration only with `--apply`, refusing unless the edited file declares
exactly the expected agent. With `--messages` it reports the thumbs-down nobody triaged and their age, and
`--max-age-days` exits 4 past the service level. Triage rows and the `feedback` table now carry the corrected SQL and
the instruction line. See [Turn triaged feedback into proposed changes](docs/how-to/genie-spaces.md#turn-triaged-feedback-into-proposed-changes).
