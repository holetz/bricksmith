---
allowed-tools: Bash(cq:*), Bash(cq.cmd:*), Read, Agent, Task
---

# /quenching-specs orchestrate — conduct a feature, an epic, a milestone or a queue

**Input**: `$ARGUMENTS` — a composite id (a feature or a declared epic: any spec whose `## Tasks` names
members, or `level: epic`), `milestone:<id>` (a numeric id is always a spec) or a list of spec
ids, and optionally `--autonomous`. Empty or ambiguous → run
`specs_read(verb="list")` and ask which on a decision sheet ([questions.md](.agents/quenching/references/specs-develop/questions.md) §The four shared mechanics §1).

This command is a launcher. The protocol (waves, routing, budgets, acceptance, audit) lives in the
`spec-orchestrator` agent definition, `agents/spec-orchestrator.md`; do not restate it.

## Workflow

### 1. Resolve the set
Resolve `cq` per [align/tool-resolution.md](.agents/quenching/references/align/tool-resolution.md)
§Resolving the tool; branch on the exit code. Close what already merged first —
`specs_write(verb="reconcile", write=true)` archives the merged specs that pass `promote`'s gate (it fetches and moves no checkout's branch or HEAD), and a
`needs-human` row is relayed to the human (an open block closes only on their `cq specs discover <id> 'unblocked: <answer>'`). Confirm each id exists with `specs_read(verb="show", spec=<id>)`. <!-- cli: the person types it -->

**The set of an epic or a milestone is `cq`'s, never this text's.** For `milestone:<id>` or a declared
epic (`level: epic`) read `specs_read(verb="next", milestone=<id>)` or `specs_read(verb="next", epic=<id>)`
(`autonomous=true` only under `--autonomous`): `order` is the set to run and `leftOut` names what stays
out and why (`needs-design`, `needs-approval`, `blocked`, `waiting`). Exit 2 stops with its message; an
empty `order` skips to step 4 with `leftOut` as the report. A feature or a list keeps its members.
**Done when:** the composite, milestone or list is verified to exist and its set is read.

### 2. Check who can run alone
Read `config_read(verb="show", effective=true)` once and take the `shared.autonomy.runAloneUpTo`,
`shared.autonomy.merge` and `shared.autonomy.maxWorkers` lines; exit 0 without a line means the
default (`low`, `policy`, `3`). Read each spec's metadata with `specs_read(verb="status", spec=<id>)`: `complexity` comes from
`records.priority.complexity` and `approved` from `records.approved`. Split the set from these
`status` payloads: **runs alone** is a spec with `approved` recorded or
a `complexity` at or below `runAloneUpTo` (`none` leaves only the approved ones); **needs a human**
is any other spec with no `approved`. For an epic or a milestone, `order` already holds only what may
run: `runAloneUpTo` adds nothing to it and no sheet is asked — the `needs-design` and
`needs-approval` rows of `leftOut` are reported. Nothing needs a
human → go to step 3. Otherwise ask once on a decision sheet, naming the specs on each side:

- **Develop now** — run `/quenching-specs develop <id>` in this session, one spec after another,
  for the specs that need a human, then launch everything. A develop of a `medium` spec costs about
  40k tokens of this session (its body and references alone are about 17k), so this is offered
  only for **two specs or fewer**; for more, end the run by listing one
  `/quenching-specs develop <id>` line per spec and `/quenching-specs orchestrate` again after.
- **Launch the independent subset** — only the specs that run alone and depend on none of the
  ones that need a human.
- **Force it** — `--autonomous`: every spec runs, and the approval is stamped
  `by=orchestrator-forced`, never `by=human`.

`--autonomous` already given → skip the question. **Done when:** the set to launch is fixed.

### 3. Launch the orchestrator
Start the `quenching-spec-orchestrator` agent with a prompt of at most 1,500 characters: the epic id,
`milestone:<id>` or the spec ids, the base branch, the word `autonomous` when it was forced, and the three values as
`runAloneUpTo=<v> merge=<v> maxWorkers=<v>`. Pass nothing else; it
carries its own protocol, and without `autonomous` it blocks a spec that still needs approval.
**Done when:** the orchestrator has returned its fixed report.

### 4. Relay
Show its per-spec blocks, `LEFT OUT:` lines and totals line unchanged. An epic is never closed and a
milestone never marked delivered by this flow. A spec in state `blocked`, `failed` or
`continue` is named with its note and left for the human; never retry it here. Then print
`report-mold.md` §The residual sheet: each such spec, each `needs-human:`/`needs-merge:` NOTE (already
in its compact `D1 …` form, per
[questions.md](.agents/quenching/references/specs-develop/questions.md) §The residual sheet),
each PR left open and each owed `/quenching-git cleanup` is a `D<n>` with option A recommended and
the exact next command. A spawn that ended without a report is not one of them: the orchestrator resumes it once from `specs_read(verb="status")` with the word `resume` before reporting.
**Done when:** the report is shown and every non-`done` spec is named.
