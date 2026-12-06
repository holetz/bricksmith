`bricksmith bundle genie-preflight` checks a project's declared Genie spaces before a deploy: every table and SQL
function they name must exist in Unity Catalog (a missing one exits 4 before planning), each parent folder is looked
up, and the read-only bundle plan is shown. It is a preview by default; only `--apply` creates missing folders and
deploys the shown plan, and a destructive plan also needs `--allow-destroy`. `--inventory` matches the deployed spaces
to the declarations by title. See [Genie spaces as code](docs/how-to/genie-spaces.md).
