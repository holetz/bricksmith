A portal run as a Databricks App no longer writes to the specs from the Tasks panel: rank, new task, note and approve
are refused before the project's launcher starts, and the screens offer none and say why. Such a write was not signed
with the caller and could be lost on restart. The local mode does not change, and the captures of the Genie, Models and
Quality panels are not covered. See [the portal how-to](docs/how-to/portal.md#run-it-as-a-databricks-app).
