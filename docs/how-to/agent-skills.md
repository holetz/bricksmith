---
type: how-to
title: "Agent skills"
description: "How to write router skills over the public CLI, check them with bricksmith agents lint and install them in Claude Code, OpenCode, Codex and VS Code with bricksmith agents install: shapes, rules AP001–AP012, budgets and the six shipped skills."
resource: "src/bricksmith/agentpack/**"
timestamp: "2026-12-08T13:00:00-03:00"
audience: both
authority: current
---

# Agent skills

An agent skill tells a coding agent which `bricksmith` command to run next. It holds no rule of its own: the rule is
the CLI's refusal and its exit code, so it holds for every agent harness and for people. `bricksmith agents lint`
checks that a skill keeps to that. [Decision 0038](../decisions/0038-skills-route-to-the-cli.md) records why.

## The shape

A pack is a directory of skills. Each skill is a router plus its flows:

```text
<pack>/
  <skill-name>/
    SKILL.md            frontmatter and one flow table, nothing else
    flows/<flow>.md     numbered steps
```

`SKILL.md` opens with frontmatter (`name`, equal to the directory, and `description`, saying when the skill applies),
then a title and one table `| Flow | File | Picked when |` whose `File` cells link `flows/<flow>.md`.

A flow is a `# ` title and numbered steps `## <n>. <name>`. A step body holds only:

- one intent line (at most 200 characters), before the command;
- exactly one fenced `bash` block with one `bricksmith <group> <command> … --json` call, `<name>` for placeholders;
- one `Done when: exit <n>.` line;
- optional `On exit <n>: <what next>.` lines.

```markdown
## 1. Check the registry

Check the registry and the project offline.

    bricksmith registry check --json

Done when: exit 0.
On exit 4: show the findings and stop; the person decides the fix.
```

(In a real flow the command sits in a fenced `bash` block.)

## The rules

| Code | Finding |
| --- | --- |
| AP001 | frontmatter missing, `name` is not the directory, `description` empty or over 1024 characters; or no skill under the root |
| AP002 | the flow table links a missing file, a flow file is not linked, or the router links no flow |
| AP003 | the router holds a step heading or a command block |
| AP004 | a step has no fenced command or more than one; a flow has no step |
| AP005 | the command is not a registered `bricksmith <group> <command>` |
| AP006 | the command lacks `--json` |
| AP007 | the arguments do not parse (placeholders become `1`; nothing runs) |
| AP008 | a shell operator (pipe, `&&`, `;`, redirect, backticks, `$(`) hides the exit code |
| AP009 | the step has no `Done when: exit <n>.` line |
| AP010 | rule text: a line outside the allowed forms, or an intent line over 200 characters |
| AP011 | an `--apply` step with no earlier preview of the same command in the flow |
| AP012 | size budget: a router over 40 lines or a flow over 80 lines |

The "no rule" check is structural: it cannot read intent, so a rule squeezed into an intent line passes. Keep intent
lines to what the step does.

## Run the lint

```bash
bricksmith agents lint --json                 # the pack shipped with the library
bricksmith agents lint path/to/skills --json  # a project's own pack, or one skill directory
```

Exit 0 is clean, 4 lists the findings (`code`, `path`, `line`, `message`), 2 is a missing path. The lint reads files
and the command parser only; it runs none of the commands.

## The shipped pack

The library ships six skills as package data under `bricksmith/agentpack/skills/`:

| Skill | Flows |
| --- | --- |
| `bricksmith-run` | `plan`, `apply`, `replay` ([running](running.md)) |
| `bricksmith-deploy-review` | `review` (ends at the `bundle apply` preview), `apply` ([bundles and jobs](bundles-and-jobs.md)) |
| `bricksmith-diagnose` | `run-report`, `job-run` ([operations](operations.md)) |
| `bricksmith-registry` | `check`, `suggest`, `debt` ([registry](registry.md)) |
| `bricksmith-panel-check` | `check` ([panel check](panel-check.md)) |
| `bricksmith-sustain` | `weekly-pass`, `platform-impact`, `cost-investigation`, `genie-incident` ([routines](routines.md), [platform knowledge](platform-knowledge.md), [FinOps](finops.md), [Genie runbooks](genie-runbooks.md)) |

A test lints the pack against the current parser, so renaming a command or a flag fails in the same change.
Installing the pack into an agent harness is `bricksmith agents install`, below.

## Install the pack in a harness

`bricksmith agents install` writes the shipped skills and registers the [MCP server](mcp-server.md) for each
supported harness, in the project's own files:

| Harness | Skills | MCP registration |
| --- | --- | --- |
| `claude` (Claude Code) | `.claude/skills/<name>/` | `.mcp.json`, key `mcpServers.bricksmith` |
| `opencode` (OpenCode) | `.opencode/skills/<name>/` | `opencode.json`, key `mcp.bricksmith` |
| `codex` (Codex) | `.agents/skills/<name>/` | `.codex/config.toml`, table `[mcp_servers.bricksmith]` |
| `vscode` (VS Code and Copilot) | `.github/skills/<name>/` | `.vscode/mcp.json`, key `servers.bricksmith` |

```bash
bricksmith agents install --json                              # preview every harness; writes nothing
bricksmith agents install --harness claude --harness codex --json
bricksmith agents install --mcp-env free --mcp-warehouse <warehouse-id> --apply --json
bricksmith agents install --no-mcp --apply --json             # skills only
```

It previews by default: one line per file, `create`, `update`, `unchanged`, `stale` or `conflict`. Only `--apply`
writes. The install owns the shipped `bricksmith-*` skill directories and the one `bricksmith` key of each MCP file:

- skill files are written byte for byte; a file inside a shipped skill directory that the pack no longer has is
  reported `stale` and left in place;
- in a JSON MCP file every other key is kept and the `bricksmith` entry is added or replaced;
- in `.codex/config.toml` the table is appended when absent; a different existing table is a `conflict` (remove it
  and rerun);
- an MCP file that does not parse (JSON with comments included) is a `conflict`: edit it by hand.

A plan with a conflict writes nothing and exits 4; a missing `--project` directory exits 2; otherwise exit 0. The
registered server runs `bricksmith-mcp --project .` (`${workspaceFolder}` in VS Code), plus `--env` and `--warehouse`
from `--mcp-env` and `--mcp-warehouse`. A load test installs into a temporary project for each harness and reads it
back the way that harness does; whether a given harness version lists the skills live is not proved by it.

## Hooks and the guardrail inventory

A hook is only a faster message: harnesses differ in which hooks they run, so a guardrail that matters is also a
refusal of a registered command, which binds every harness and every person. Everything the library ships to a
project (this pack, the project template, the plugins) therefore holds no hook that lacks a mapped refusal.

`bricksmith.agentpack.INVENTORY` lists each shippable hook id with the command that refuses the same thing, the exit
code it returns and the test that runs that refusal with no hook anywhere:

| Hook | Refusal | Exit |
| --- | --- | --- |
| `compute-policy` | `bricksmith bundle apply <plan> --apply --json` on a compute the target does not allow | 4 |
| `registry-override` | `bricksmith registry check --json` on a column type that bypasses the registry | 4 |

`check_guardrails` scans a payload for hook declarations (a file in a `hooks` or `.githooks` directory, a
`hooks.json`, a `hooks` object in a `settings*.json`, a `.pre-commit-config.yaml` hook `id`) and returns `GR001` for
a hook with no inventory entry, `GR002` for a refusal that is not a registered command and `GR003` for a proof test
that does not exist. The test suite runs it over the shipped payload, so adding a hook without its refusal fails in
the same change. A guard with no CLI refusal (a branch switch in a shared checkout, say) belongs to the harness and
is not shipped as a hook.

## The context budget

Every router, flow and MCP tool schema a harness loads costs context before the agent acts, and the cost grows one
addition at a time. `bricksmith.agentpack.budget` declares the limits in characters (a token is about four; this is
not runtime token accounting) and `check_budgets` measures the shipped pack and the `bricksmith-mcp` tool catalog
(each tool's `tools/list` entry as compact JSON, built without connecting to a workspace):

| Code | Limit | Budget |
| --- | --- | --- |
| BG001 | one flow file | 900 |
| BG002 | one router (`SKILL.md`) | 750 |
| BG003 | one skill, router plus flows | 2,600 |
| BG004 | the whole pack | 9,500 |
| BG005 | one tool entry | 1,100 |
| BG006 | the whole tool catalog | 9,500 |

Each finding names the item, its size and its budget. The test suite runs the check, so an addition that crosses a
limit fails in the same change; raise the constant in `budget.py` only in a reviewed change that says why. The line
budgets of AP012 stay as they are.
