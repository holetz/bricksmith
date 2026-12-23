---
allowed-tools: Bash(cq:*), Bash(cq.cmd:*), Read, Grep, Glob, Edit, Bash(python3:*), Bash(py:*), AskUserQuestion, Task
---

# /quenching-specs develop — compose a spec, argue with it, and settle its go

**Input**: `$ARGUMENTS` — a spec id, or a description of what to work on.

Takes one spec from wherever it is to worth building, in one pass: resolves what execution
discovered, **composes** what is missing until the spec is `ready`, **refines** it where a risk or
the human asks for an argument, and settles the go-ahead.

**A `§X` below is an address.** Load it by section, several in one call; a unique prefix resolves:

```text
components_read(verb="read", path="<the cited file>", sections=["§The pass", "§The four shared mechanics"])
```

**Every step is a file of its own.** Load it whole when the step begins, with the client's file
reader (`Read`), from `.agents/skills/quenching-specs/references/specs-develop/<file>`
(`components_read(verb="read")` without `sections` returns only its heading index). The step file
names the `§` sections it uses.

## Who answers

`specs_read(verb="status", spec=<id>)` returns the stage, which says where composing starts. The
session then lists the decisions the execution needs and works out who answers each:

| Track | When | What happens | `approved` stamp |
| --- | --- | --- | --- |
| simple | evidence answers every decision | the session composes everything and announces what it will do | `by="session"` |
| complex | at least one decision depends on the human | the session drafts, then asks in batches | `by="human-in-context"` |
| declared autonomy | the input says `autonomous` | the simple track, with no refine; what evidence does not answer goes to `## Open Decisions` | `specs_write(verb="record", spec=<id>, name="approved", by="orchestrator-forced")` |

The track changes who answers, and every stage that runs does its full work on all three. Under
`autonomous`, `approved` is the only judgment recorded: `priority` stays as it is on disk.

## Limits of the whole pass

- **The pass writes the spec and only the spec.** A change to code, `/docs/`, a skill or a workflow
  becomes a task that `/quenching-specs execute` builds, even when it is two lines and the ask wants
  it now. A durable rule, an understanding or a term is offered as `/quenching-knowledge add`,
  `learn` or `define`.
- **It writes once, at step 7.** Answers accumulate until then, so an abandoned pass leaves the spec
  as it was.
- **An answer belongs to whoever gave it.** What nobody answered goes to `## Open Decisions` with how
  it will be decided. An explicit none, a decision or an approval is attributed to a person only when
  that person gave it: execution builds on it as settled.
- **`## Proposal` changes only with the human's yes.** An ask that replaces the spec's subject is a
  new `/quenching-specs create`.
- **A follow-up outside this spec is one `## Discoveries` line**, written with the step 7 edit. A new
  spec is created here only to resolve a discovery as `promoted:`.
- **A sub-agent reads and returns a table.** Every question, write and confirmation stays in this
  session.

## Workflow

Run the steps in order. Steps 1 and 2 are one call, so load both together; step 3 links the
sub-steps `3b`, `3c` and `3d`.

Run it from [step 1](.agents/skills/quenching-specs/references/specs-develop/step-1-resolve.md), read whole.

Run it from [step 2](.agents/skills/quenching-specs/references/specs-develop/step-2-read-state.md), read whole.

Run it from [step 3](.agents/skills/quenching-specs/references/specs-develop/step-3-derive.md), read whole.

Run it from [step 4](.agents/skills/quenching-specs/references/specs-develop/step-4-compose.md), read whole.

Run it from [step 5](.agents/skills/quenching-specs/references/specs-develop/step-5-refine.md), read whole.

Run it from [step 6](.agents/skills/quenching-specs/references/specs-develop/step-6-consolidate.md), read whole.

Run it from [step 7](.agents/skills/quenching-specs/references/specs-develop/step-7-apply.md), read whole.

Run it from [step 8](.agents/skills/quenching-specs/references/specs-develop/step-8-close.md), read whole.
