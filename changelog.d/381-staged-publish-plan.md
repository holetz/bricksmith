Publishing a staged run: `bricksmith publish --plan <staged plan> [--report <run report>] [--group NAME] --apply`
swaps a group of staging tables onto their consumed names together or not at all. The previous version of every
destination is recorded first (`--out` keeps the publish record), swaps are Delta deep clones, and a swap that fails
undoes every swap already made (`RESTORE TABLE … TO VERSION AS OF`, or a drop for a new table). Groups are declared
freely under `[publish.groups]`, default every staged table of the run; protected destinations need
`--authorize <table>:publish`. Without `--apply` it only previews. See [Publishing a staged run](docs/how-to/publishing.md).
