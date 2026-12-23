# The `.agents/quenching/bin/cq specs` surface — provider operations and their payloads

## The `.agents/quenching/bin/cq specs` tool surface

Every subcommand takes `--json` and returns a strict exit code: **0** ok · **1** findings · **2**
refusal. Branch on the code and the JSON. An external backend runs through the vendor's `gh` or `az`,
and a missing binary is a refusal that names it.

A body calls the **tool**. The **command** is its CLI form, for a session with no `quenching` server
and for the flags no tool publishes
([align/tool-resolution.md](.agents/quenching/references/align/tool-resolution.md)
§Citing a verb in a body).

<!-- cli: fallback -->
| Tool | Command | Use |
| --- | --- | --- |
| `specs_write(verb="create")` | `.agents/quenching/bin/cq specs new <name> [--title T] [--verification P] [--subject KEY] [--type KEY] [--tags LIST] [--complexity LEVEL]` | store a new spec in `plans` with `## Problem` as its only section by default. Reports the locator and the ID every later verb takes. With a card configured the card is created first and its native number is the ID; `--card <n>` adopts an existing issue or work item instead (refused by a tracker backend). Stamps `date:`. `--subject` applies a declared `subjects.<KEY>`'s parent (where the backend has one) and fixed tags, added to `--tags`. Stdin carries N sections in the multi-heading stream of `section --write`; it must open on a canonical `## <Heading>` (`sp-stray-heading`, `sp-write-duplicate-heading`). A line break or control character in a title or tag refuses (`sp-bad-title`, `sp-bad-scalar`) |
| `specs_read(verb="list")` | `.agents/quenching/bin/cq specs list [--json] [--lean] [--full] [--phase plans|archive|all] [--limit N] [--offset N]` | the open specs (`plans`), by folder and derived stage; `--phase all` adds the archive (thousands of specs), `--phase archive` is the archive alone. `--json` is lean unless `--full` asks for the stage-and-tasks shape; `--limit` (1–200) and `--offset` page as the tool does, adding `returned`, `offset` and `nextOffset`. `--lean` is a tracker backend's cheap index, without the fields the ranked table derives from the document |
| `specs_read(verb="status")` | `.agents/quenching/bin/cq specs status --spec <id> [--json]` | sections present, derived stage, task progress with recorded subjects, the records, and the outstanding gates |
| `specs_read(verb="section")` · `specs_write(verb="section_write")` | `.agents/quenching/bin/cq specs section <id> "<heading>[,<heading>…]" [--write [--clear]]` | reads N sections in one call, in the order asked; `--write` writes N in one call, all or nothing ([artifacts.md](.agents/quenching/references/specs-develop/artifacts.md) §Writing a section through stdin). An empty body refuses (`sp-write-empty-body`); `--clear` restores the template's guidance |
| `specs_read(verb="show")` | `.agents/quenching/bin/cq specs show --spec <id> [--task ID]… [--full]` | the map of headings and task ids (the default), one task's line and metadata, or the whole document under `--full` |
| `specs_read(verb="artifact_list")` · `_read` · `_write` · `_rm` | `.agents/quenching/bin/cq specs artifact list\|read\|write\|rm [--spec <id>] <name>` | the artifacts tree: `specs/artifacts/<id>/<name>` on the specs branch, `specs/artifacts/_handoffs/<name>` when `--spec` is omitted; `<name>` is one path segment, UTF-8 text only, 1 MiB at most; `write` takes the body from stdin or `--from` (an empty stdin refuses `sp-artifact-empty`; the tool requires `from_path`). A backend with no such capability refuses `sp-artifact-unsupported`. |
| `specs_write(verb="record")` | `.agents/quenching/bin/cq specs record <id> <name> [--set FIELD=VALUE]…` | read or **merge** one frontmatter record: fields not named survive. A write-once record already set refuses (exit 2) with its value |
| `specs_write(verb="tags", spec=<id>, value="a,b")` (the other four: CLI) | `.agents/quenching/bin/cq specs tags\|assignee\|start\|target\|end <id> [value]` | read or set one of the five state keys; `tags` **replaces** the whole list |
| `specs_write(verb="verification", spec=<id>, policy=<policy>)` | `.agents/quenching/bin/cq specs verification <id> [<policy>]` | read the policy in force and whether it was declared, or set it |
| `specs_write(verb="title", spec=<id>, title=<text>)` | `.agents/quenching/bin/cq specs title <id> [<text>]` | read or set the `title`, quoting it where YAML needs; the `# <TITLE>` heading in the body stays as it is |
| `specs_read(verb="config")` | `.agents/quenching/bin/cq specs config [--json]` | the repo's declared parameters — the backend, the specs branch, `worktreeSetup`, `azureStates`, `azurePlacement`, `azureColumns`, `subjects`, `tagCatalog` |
| `specs_write(verb="promote")` | `.agents/quenching/bin/cq specs promote <id> --to archive [--outcome done\|abandoned] [--force]` | the gated transition to the archive, which also closes the card; **exit 2** with the missing list. `done` with open tasks refuses and lists them; `abandoned` is always allowed. `--force` is a person's call |
| `specs_read(verb="next", spec=…)` | `.agents/quenching/bin/cq specs next --spec <id> [--json]` | the single next action, carrying the task's `verify`/`files`/`pattern`/`[P]`; skips `[!]` |
| `specs_read(verb="next", epic=…)` | `.agents/quenching/bin/cq specs next --epic <id> [--json] [--limit N] [--offset N]` | the members ready to run now; `nextOffset` names the next page, `readyTotal` counts them all. A task line the grammar does not read comes in `malformedTasks`, counts in `remaining` and keeps `finished` false |
| `specs_read(verb="next")` | `.agents/quenching/bin/cq specs next --front [--json] [--table] [--columns C,C] [--order rank\|priority]` | the **ranked candidate list**. `--table` prints the report's spec table, to quote as printed; `--columns` picks a subset of its columns; `--order priority` ranks by the human's `priority.level` alone. `--table` with `--json` refuses (exit 2). A spec in state `sp-task-malformed` is one `next --spec` refuses until its task lines are fixed |
| `specs_write(verb="task")` | `.agents/quenching/bin/cq specs task --spec <id> --check ID [--subject LINE] [--commit SHA] \| --uncheck ID \| --block ID --reason MSG` | flip, record or block a checkbox; pass `--commit` together with `--subject` |
| `specs_write(verb="discover", spec=<id>, text=<text>)` | `.agents/quenching/bin/cq specs discover <id> <text>` | append one line to `## Discoveries` |
| `specs_read(verb="parallel")` | `.agents/quenching/bin/cq specs parallel --spec <id> [--json]` | verify each `[P]` group's `files:` sets are disjoint — **exit 1** when any group is ineligible |
| `specs_read(verb="schedule")` | `.agents/quenching/bin/cq specs schedule [--spec <id> \| --all] [--json]` | the schedule derived from `dependsOn` plus `start`/`target`/`end` (a declared `end` is the finish) — `earliestStart`, `earliestFinish`, `slipDays`, `critical`, `criticalPath`; **exit 1** on a cycle, nothing written. `--all` schedules every spec in the store (archived and edge-less included) and adds `composites` — member id → the composites that name it, with label and wave; with `--spec` it refuses `sp-conflicting-selection` |
| `specs_write(verb="depends")` | `.agents/quenching/bin/cq specs depends <id> [--add 12,34] [--remove 12] [--json]` | read or edit the `dependsOn` key (ids of this store); idempotent, **exit 2** and nothing written on an unknown id, a self-reference or an edge that would close a cycle |
| `specs_read(verb="validate")` | `.agents/quenching/bin/cq specs validate [--spec <id>] [--phase plans|archive|all] [--by-code] [--full] [--with-specs]` | the canonical heading set (the open specs by default; `--phase all` sweeps the archive too, `--spec` reaches any phase), the stage-scoped rule, the `sp-*` vocabulary. `--by-code` renders the same sweep as one line per `(code, severity)` with the count and the specs. Without `--spec` the sweep answers with that summary by default (the JSON omits the spec lists unless `--with-specs`); `--full` returns every finding of the store |
| `specs_read(verb="doctor")` | `.agents/quenching/bin/cq specs doctor` | workspace shape: the two folders, strays, older layouts, each with its remedy |
| — (CLI only) | `.agents/quenching/bin/cq specs migrate` | one-way fold to the current layout (`backlog/` + `ready/` → `plans/`, and v1 three-file folders → one file); **exit 2** when there is nothing to migrate; `specs/archive/**` is left as it is |
| — (CLI only) | `.agents/quenching/bin/cq specs export --spec <id> \| --all [--out DIR]` | dump the canonical markdown to disk: a rescue copy that nothing reads back |
| — (CLI only) | `.agents/quenching/bin/cq specs delegate <id> [--send] [--custom-agent NAME]` | the GitHub Copilot cloud agent's task: without `--send` it prints the delegation brief; with it, hands the brief to `gh agent-task create --base <branch.work>`. Refuses an unapproved spec, a missing `branch:`/projection/provider, a branch absent from `origin` and a missing projected runner agent |
| `specs_external(verb="push")` | `.agents/quenching/bin/cq specs push [--drop <id>]…` | send every pending write of the clone in one push that leaves the store branch a single parentless commit; `--drop <id>` (repeatable) discards that spec's pending writes first. A repository that declares no git store refuses `sp-push-no-store` (exit 2) |

A value that carries a line break or a control character refuses (`sp-bad-scalar`). The declared
backend is read by `specs_read(verb="config")` and changed only by the align.

The template `specs_write(verb="create")` stamps is `assets/specs/templates/spec.md`, with the same
content embedded in `.agents/quenching/bin/cq specs` for an install without assets: edit both. Keep
its guidance in HTML comments or `<placeholder>`, which `has_real_content()` ignores.

### Resolving the tool

Per [align/tool-resolution.md](.agents/quenching/references/align/tool-resolution.md)
§Resolving the tool: bare `.agents/quenching/bin/cq specs`, with `Bash(cq:*)` in the body's
`allowed-tools`.
