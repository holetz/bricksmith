# Specs execution — delegation and parallelism

This file owns the bounded delegation, parallelism and knowledge-boundary rules used by the
execution loop. The verify/commit mechanics and the handoff cadence live in focused siblings.

## Declared versus emergent `/docs/`

<!-- rules -->

A task writes a `docs/standards/` doc **only when the task itself names it** — the path bulleted
under `## Impact`'s parsed `### Standards this spec will write into docs/standards/` sub-heading,
and named by that task. That doc is part of the task's deliverable: it is written before the
commit, reviewed in the same diff, and stamped `authority` honestly — `current` when the task
actually proved the rule, `background` when it is agreed but not yet proven.

Everything else the work reveals — a gotcha, a second-order consequence, a rule nobody had thought
of — costs **one line and no authoring**:

```text
specs_write(verb="discover", spec=<id>, text=<what was found, one line>)
```

The exception is a **pre-existing error** diagnosed and proved on the base
(`/docs/standards/workflows/task-execution.md` §Pre-existing errors): a declared `[fix-preexistente]`
task, whose own `files:` the executor honours as any other, or a spec captured with `specs_write(verb="create")` and the
line `promoted: <id>`.

It is captured **indiscriminately**. The lines are resolved by `/quenching-specs develop`'s
discoveries stage, and the doc an emergent finding deserves is written by
`/quenching-specs conclude` at distillation.

A task that writes into `/docs/` is not delegated — §Delegating an executor.

## Delegating an executor — permitted, and bounded

<!-- rules -->

An executor sub-agent (`Task`) is **permitted** for a task when both hold; it is spawned per file
or per section of tasks, never per task (§The cost of delegating, and when it inverts):

- the task declares `files:` — the sub-agent gets a bounded scope, not the whole repo;
- the task writes nothing under `/docs/`.

Pin it to the session model, with one exception: **the `haiku` rung is a model downgrade decided
per task, inside the one sub-agent that owns the file or the section — not a spawn per task.** When
`specs_read(verb="estimate", spec=<id>, task=<tid>)` reports `smallTierEligible: true` — an
executable `verify:` whose tests sit outside the task's `files:` (`oracleProtected`), nothing under
`/docs/` or `knowledge/`, and a projected context at or under 80k — that task may run on
`haiku` for ONE attempt. A failed `verify:` returns the task to the session model, which corrects on
the diff; a second failure goes to the human. The self-review (5d) reads the diff on the session
model before the tick. `smallTierEligible: false`, or no estimate → the session model. Judgment
never descends, and `/quenching-knowledge import-memory`'s classifiers stay never-`haiku`:
they authorize a deletion and have no oracle.

**The orchestrator keeps, without exception:** spec selection, the isolation, every
confirmation, every `specs_write(verb="task", action="check")` flip, every `specs_write(verb="task", action="block")` marker, every
`docs/standards/` write, every `specs_write(verb="discover")` line, the commit, and the decision to pause. The
sub-agent writes code inside its declared files and reports back — it never talks to the human and
never touches the spec's bookkeeping.

### The cost of delegating, and when it inverts

<!-- rules -->

**Permitted is not free, and the account runs the other way more often than it looks.**

The cost rule has one owner, `/docs/standards/automation/context-discipline.md` §What a delegated
executor costs: **delegate by file or by section of tasks, never task by task**, run the
self-review inside the sub-agent, and where the tasks are small and the shared file is large, keep
the work. This section only points to it; the permission above is the part this file owns.

The delegation is a `Task`, not `context: fork` — §Tooling asides.

### Parallelism must be earned

<!-- rules -->

Two tasks run concurrently **only** when all three hold:

1. a `[P]` marker was set on both **at definition time** — never inferred while executing;
2. their declared `files:` sets are **provably disjoint** (`.agents/quenching/bin/cq specs` checks this mechanically —
   see §The `[P]` check);
3. neither writes into `/docs/`.

Serial is the default and needs no marker. Without proven file disjunction, parallel execution
trades wall-clock for merge conflicts and loses on both.

### The `[P]` check

<!-- rules -->

```text
specs_read(verb="parallel", spec=<id>)
```

Reports each `[P]` group and whether it is `eligible`. Exit **0** when every marked group is
eligible, **1** when any group overlaps or lacks `files:`, or the id is unknown, **2** when no store
answers. **Branch on that, never on judgment**: a group not reported eligible runs serially, and
the report says why.
