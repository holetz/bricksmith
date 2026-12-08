---
type: how-to
title: "Agent skills"
description: "How to write router skills over the public CLI and check them with bricksmith agents lint: the skill and flow shapes, the rules AP001–AP012, the size budgets and the five skills the library ships."
resource: "src/bricksmith/agentpack/**"
timestamp: "2026-12-07T19:00:00-03:00"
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

The library ships five skills as package data under `bricksmith/agentpack/skills/`:

| Skill | Flows |
| --- | --- |
| `bricksmith-run` | `plan`, `apply`, `replay` ([running](running.md)) |
| `bricksmith-deploy-review` | `review` (ends at the `bundle apply` preview), `apply` ([bundles and jobs](bundles-and-jobs.md)) |
| `bricksmith-diagnose` | `run-report`, `job-run` ([operations](operations.md)) |
| `bricksmith-registry` | `check`, `suggest`, `debt` ([registry](registry.md)) |
| `bricksmith-panel-check` | `check` ([panel check](panel-check.md)) |

A test lints the pack against the current parser, so renaming a command or a flag fails in the same change.
Installing the pack into an agent harness is a separate command.
