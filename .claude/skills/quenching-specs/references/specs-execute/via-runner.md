# /quenching-specs execute — via the spec-runner

Loaded only when `shared.autonomy.executeVia` is `runner` (the default) and step 1 resolved one spec; the flow
index is [execute.md](.agents/skills/quenching-specs/references/execute.md). It replaces steps 2 to 7: the
runner follows them in its own context, this session only launches it and relays what it returns.
A sub-agent never loads this file (it holds no `Task`, and a runner that delegated would loop).

**1. Settle `approved`, then launch one `spec-runner`.** `approved` unset in `specs_read(verb="status", spec=<id>)` →
settle it here first, per [step 3](.agents/skills/quenching-specs/references/specs-execute/step-3-settle-the-approval.md):
the runner never stamps it, and a spawn that only returns `blocked` is wasted. Launch with `Task`, for the resolved id, and nothing else in the same call; pass `model` explicitly, by the route of `spec-orchestrator.md` step 2 (`complexity` from `records.priority.complexity`: `opus` on `high` or `xhigh`, else `sonnet`), never the runner's frontmatter default.
The prompt is a **pointer brief** of at most 1,500 characters, the shape the orchestrator uses
(`spec-orchestrator.md`, step 3): the fixed text first, the variables last.

```text
Base: <base>. Return format: agents/spec-runner.md, section "Return format". No git stash, checkout or reset; work only in your worktree.

Spec: <id>
Worktree: <the path this session already stands in, else "none (cut your own)">
Branch: <only when this run's input asked for a plain branch, in the human's words>
```

The brief never carries the word `autonomous` or `conclude`: the runner builds the tasks and
returns, and the decision dialogue stays here.

**2. Relay the fixed report as it came back**, never rewritten or summarised away. Then by `STATE:`:

- `continue` with `NOTE: execute-done:` → every task is checked; offer `/quenching-specs conclude <id>`,
  or run it here, unasked, when this run declared autonomy.
- `blocked` with `NOTE: needs-human:` → this session asks the human, on the decision sheet the NOTE
  carries; stamp `approved` (`by=human-in-context`) when that was the question, then launch the
  runner again with the same brief and the `WORKTREE:` it reported.
- `failed`, or any other `blocked` → report it with its `NOTE` and stop; never re-run it silently.

**Done when:** the runner's report was relayed and the next step named.
