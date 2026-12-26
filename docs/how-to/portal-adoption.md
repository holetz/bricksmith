---
type: how-to
title: "Adopt the portal in an existing project"
description: "How a Databricks project that already runs quenching adds the portal step by step: configure bricksmith.toml, choose an AI provider, register its own panels, feed the execution trace, map its quenching configuration and migrate gradually."
resource: "src/bricksmith/portal/**, src/bricksmith/ai/**"
timestamp: "2026-12-05T20:00:00-03:00"
audience: both
authority: current
---

# Adopt the portal in an existing project

This guide is for a project that already has its own tasks, queue and [quenching](https://github.com/holetz/bricksmith/blob/main/docs/project/spec-workflow.md)
setup. Nothing here replaces them: the portal reads what the project already writes, and every step below can stop
the day it is enough. The [portal page](portal.md) is the reference for each piece.

## 1. Install and look

```bash
pip install 'bricksmith[portal]'
bricksmith portal panels --project . --json   # every panel's state, no server
bricksmith portal open --project .            # the same project in the browser
```

Panels that cannot work yet (no profile, no warehouse, no spec store) report `unknown` with the reason; nothing fails.
The built-in panels already read what exists: the **Tasks** panel reads the project's spec store, **Runs** reads the
local run history and **Jobs** reads the bundle's jobs.

## 2. Configure `bricksmith.toml`

```toml
[portal]
profile = "my-dev-profile"    # explicit; DEFAULT is refused
warehouse = "<warehouse-id>"  # what the data panels read
panels = ["home", "tasks", "runs", "jobs"]   # omit to show every registered panel
refresh_seconds = 60
```

Pick one Databricks profile for the portal and name it; it never falls back to another. Flags such as `--profile` and
`--panel` override the table for one run. Use `--read-only` while people get used to it.

## 3. Choose the AI provider

The assistant and the Genie triage are optional and send nothing without a user action. Declare one provider in the
`[ai]` table and the portal uses it:

```toml
[ai]
default = "claude"

[ai.providers.claude]
kind = "claude-cli"     # the local Claude Code CLI, headless, no API key
```

The other kinds are `databricks` (an AI Gateway or serving endpoint through an explicit profile) and `openai` (any
OpenAI-compatible endpoint, with the key read from an environment variable named in the table). See
[LLM providers](ai.md) for every key, the command line and the token proxy.

## 4. Register the project's own panels

A project adds a front by writing a `Panel` and registering it in its package metadata:

```toml
[project.entry-points."bricksmith.portal.panels"]
reviews = "my_package.portal:Reviews"
```

The portal loads it next to the built-in panels, in the section it declares, with its state in the overview, its items
in the home queue and its summary in the desktop tray. A panel that fails to load or breaks the contract shows up as
`unknown` with the reason. The full contract, with a worked example and the screen module, is in
[Add a panel](portal.md#add-a-panel).

## 5. Feed the execution trace

If the project runs its own queue or orchestrator, show it on the Runs timeline by writing one JSON file per run under
`<project>/.bricksmith/traces/`, with the planned and actual offsets of each task. Any executor can write it, and
the format is in [Jobs and runs](jobs-and-runs.md#write-an-execution-trace-from-another-executor). A project that
runs through bricksmith's own runner gets the run log with no extra step.

## 6. Map the quenching configuration

The **Tasks** panel talks to the project's own launcher, so the portal follows the project's quenching setup instead
of redefining it:

| In the project | What the portal does |
| --- | --- |
| `.agents/quenching/bin/cq`, or `QUENCHING_CQ` | the Tasks panel's primary source (`--json` verbs); without either it reads the `quenching` store branch, read-only |
| `shared.git` (protected branches, branch and subject patterns) | untouched: the portal writes only through the store's own verbs, which apply the same patterns and hooks, and it never pushes |
| dispatch bodies and who may decide | stay the project's: the portal only asks the store; approve needs `approver`; rank, capture and notes need `operator` (under a Databricks App no panel writes to the specs) |

Rank, capture, note and approve stay pending in the store exactly as the command line leaves them. Keep the hooks
installed (`cq deploy --write` after a quenching upgrade) so the portal's writes obey the same gates as anyone's.

## 7. Migrate gradually

1. Run `bricksmith portal open` read-only for a week next to the current way of working.
2. Turn on the Tasks board and use its Decide view for approvals; keep everything else as it is.
3. Add one project panel for the front people ask about most; keep the rest in their current tools.
4. Feed the trace so the Runs timeline covers the project's own executor.
5. Give the team the [desktop app](desktop.md) for warnings in the tray.
6. To let the team reach the portal without running it, move to a shared
   [Databricks App](portal.md#run-it-as-a-databricks-app) with role groups. Keep approvals on a local portal or `cq specs`:
   no panel writes to the specs there.

Each step is reversible by removing its line from `bricksmith.toml` or its entry point from the package.
