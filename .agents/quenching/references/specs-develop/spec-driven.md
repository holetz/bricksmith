# Spec-driven document — lifecycle, identity and gates

The format of the spec document: identity, frontmatter, canonical sections, gates, derived stages,
the executor contract and the boundary with the OKF bundle.

A spec is a document on the `quenching` branch (the git store), with an optional tracker card as its
human-facing projection. The `github` and `azure-boards` backends, which keep the document in the
tracker item, are deprecated but work. Every command reads and writes it through
`.agents/quenching/bin/cq specs`, whatever the backend.

## Contents

`components_read(verb="read", path=<this file>)` returns the heading index; `sections=[…]` addresses one.

## The scale

Two independent dimensions: the **depth** of the definition, which the session computes, and the
**autonomy**, which only the human declares.

**Depth follows a trust criterion.** The session may approve and build a spec when every decision the
execution needs is resolved by evidence in the repository, answered by the human, or covered by a
criterion written into the spec. On the spec itself that reads as: the ten ready sections closed, no
`## Open Decisions` line the execution depends on, and `files:` and `verify:` on every delegable task.
The session asks only what evidence does not answer and what would be expensive to undo.

| Path | How it is reached | Who answers | `approved.by` |
| --- | --- | --- | --- |
| Simple | the criterion closes from evidence alone | the session, which reports what it will do | `session` |
| Complex | decisions remain that evidence does not answer or that are costly to undo | the human, one batched round at a time; then the session decides alone | `human-in-context`, the go read from the conversation; `human` only when the client confirmed it |
| Autonomous | the human **declared** autonomy | the session, to the end, returning only the conclusion | `orchestrator-forced` |

Declared autonomy covers what the human declared. Merge and deploy need it; widening a grant or
lowering a bar still goes to the human.

`priority.complexity` (`low` · `medium` · `high` · `xhigh`) records the depth, and
`shared.autonomy.runAloneUpTo` caps the complexity that runs without `approved`. Absent reads as
`high`, the side on which a wrong guess costs a refine and not an unauthorized build.

**Building is the same on every path**: every stage runs in one session and stops only for a question
that needs a human or an actual blocker. An unattended build closes with
`Skill("quenching-git", "pr-create <id>")` after the green gate; the others name that handoff for the
human.

Define in the session that can ask: a sub-agent without a question tool returns `STATE: blocked` with `NOTE: needs-human:` carrying the sheet ([questions.md](.agents/quenching/references/specs-develop/questions.md) §The residual sheet).

## The spec document

One spec is one document for its whole lifecycle; phases enrich it. The document is the source: a
comment on the card is discussion, and an edit to the card's body is overwritten at the next
transition. The phase (`plans` or `archive`) is the document's directory; stage and outcome derive
from the document.

`promote` archives it on the `quenching` branch and closes the card. Everyone reads that branch at
once, so a `done` spec is archived after its work is merged: `promote --outcome done` refuses while
the work ref is not in `origin/<base>`, and `specs_write(verb="reconcile", write=true)` is the
post-merge close that every route to a merge runs. `## Outcome` is written before the PR.

## Identity: the spec ID and the locator

The `<id>` is the card's native number, or the branch's counter when there is no card. Every command
and cross-reference names the ID. The file path and the card URL only locate the document, and the
title is descriptive. A missing ID is a refusal (exit 2). The capture date is `date:` in the document.

## Frontmatter

Frontmatter records human judgments. The filesystem, git and section presence record the rest.

| Key | Required | Written by | Meaning |
| --- | --- | --- | --- |
| `slug` | always | `create` | the identity key; `validate` compares it to the filename |
| `title` | always | `create` | one line that names the change; the source of the `Summary` column and of the card's title |
| `date` | always | `create` | `YYYY-MM-DD`, the capture date |
| `verification` | optional | `create` / `develop` | `per-task` · `per-section` (default) · `end-of-plan`; set later with `specs_write(verb="verification")` |
| `priority` | once ranked | `triage` | `{level, criticality, complexity, date}`; `create` and `develop` may also write `complexity` |
| `refined` | once interrogated | `develop` | `{mode, date}` |
| `approved` | once approved | `develop`, or `execute` inline | `{date, by}`: that this spec may be built, and on whose authority. `by: human` is a person's word the client confirmed; `human-in-context` a person's go read in the conversation; `orchestrator-forced` a declared-autonomy run's; `session` the simple path's; `low-gear` historical. Absent reads as `human` |
| `branch` | once building | `execute` | `{base, work}`; equal values mean it was built in place |
| `pr` | once opened | `conclude` | `{number, url, date}` of an open PR, restamped if it is recreated |
| `reviewed` | once reviewed | `conclude` | `{date}`: the whole branch diff was read |
| `merge` | once merged | `/quenching-git merge` | `{strategy, subject, pr}`, stamped after the merge is confirmed. `rebase` and `fast-forward` create no merge commit, so `subject` is an explicit none; `pr` is refused under `fast-forward` (`sp-merge-pr-no-route`) |
| `outcome` | at archive | `conclude` | `done` · `abandoned`, stamped by `promote --to archive` |

An absent record is a *not-yet*. `approved`, `branch`, `merge` and `outcome` are `writeOnce: true`.
The command that owns `priority`, `refined`, `pr` or `reviewed` may restamp it. Each record is written
by its owner only. The shapes are in `assets/specs/schema.json` under `frontmatter.records`.

`tags`, `assignee`, `start`, `target` and `end` are state, each a first-level key with its own verb:
`specs_write(verb="tags", spec=<id>, value=…)`, and `cq specs <key> <id> [value]` for the other four.
At capture, `specs_write(verb="create", tags=…)` folds in the fixed tags of the declared
`subjects.<KEY>`. The card shows tags and assignee as labels and assignees.

## The thirteen sections

The canonical set, in order. The headings are a parsed contract, always in English, and `validate`
flags any other. The language of the body is declared in `docs/standards/agents/communication.md`.

| # | Heading | Phase | Moment |
| --- | --- | --- | --- |
| 1 | `## Problem` | definition | decision |
| 2 | `## Proposal` | definition | build |
| 3 | `## Out of Scope` | definition | build |
| 4 | `## Impact` | definition | build + **parsed** |
| 5 | `## Validation` | definition | close (plus the `verify:` fallback) |
| 6 | `## Design` | definition | build |
| 7 | `## Alternatives Considered` | definition | decision |
| 8 | `## Open Decisions` | definition | decision |
| 9 | `## Risks` | definition | decision |
| 10 | `## Handoff` | execution | build |
| 11 | `## Tasks` | execution | build |
| 12 | `## Discoveries` | execution | — |
| 13 | `## Outcome` | archive | close |

The moment says who loads a section: `build` is what `/quenching-specs execute` reads
(`specs_read(verb="section", spec=<id>, moment="build")`), `decision` is what the human weighs before
building, and `close` belongs to `/quenching-specs conclude`. `## Discoveries` is resolved later, by
`/quenching-specs develop`.

## The gates and the stage-scoped explicit-none rule

A section is required only once its own gate is reached. Before that, its absence is a *not-yet*.

| Gate | Required sections |
| --- | --- |
| `new` (creation) | `## Problem` |
| `ready` (**derived**) | the nine definition sections (`## Problem` … `## Risks`) **and `## Tasks`** |
| `ready` (warning only) | `## Handoff` non-empty |
| `promote → archive/` | `## Outcome` — and, for `done`, the work ref merged into `origin/<base>` |

`ready` says the spec is complete, and the tool hands out no task until it is. The authorization to
build is a separate fact, `approved:`.

A section counts as filled by three rules:

1. `- none — <reason>` counts as filled.
2. A heading present and empty is malformed, and refuses.
3. A heading absent before its gate is legal.

The sets live in `assets/specs/schema.json`.

## Derived stages

Computed from the sections and records on every read; the most advanced match wins.

| Stage | Derived from |
| --- | --- |
| `captured` | only `## Problem` filled |
| `proposed` | `## Proposal` filled |
| `designed` | `## Design` filled |
| `refined` | a `refined` record in frontmatter |
| `ready` | the ten gate sections filled |
| `approved` | an `approved` record in frontmatter |
| `executing` | any `[x]` or `[!]` box |

A human may approve before every section is filled, so `approved` sorts after `ready`. A filled
`## Handoff` changes no stage: a spec may declare post-merge validation there before it is built.

## `## Impact` — the one parsed declaration

`validate` reads the `docs/standards/**.md` paths bulleted under `### Standards this spec will write
into docs/standards/` and emits `sp-impact-uncovered` (warn) for any path no task names. The shape of
the whole section is in [artifacts.md](.agents/quenching/references/specs-develop/artifacts.md)
§`## Impact` — the parsed sub-heading.

A bullet may carry a `§` address beside its path (`docs/standards/automation/skills.md §The verifier`)
to name the sections the tasks must honor. Without one, `/quenching-specs execute` reads the file
whole.

## `## Tasks` and the `[!]` blocked marker

Checkboxes `- [ ] <id> <text>` under `### N. <Section>` headings, with optional `files:` / `verify:` /
`pattern:` / `subject:` / `commit:` / `[P]` metadata
([artifacts.md](.agents/quenching/references/specs-develop/artifacts.md) §Execution metadata).
`specs_write(verb="task", spec=<id>, action="check", task=<id>)` flips a box after the task's commit
and records its `subject:` and `commit:`, so a failed remote write can be retried from them
([execution.md](.agents/quenching/references/specs-execute/execution.md) §The commit).

A blocked task carries its reason, and `next` skips it:

```markdown
- [!] 2.3 Implement the gate check — blocked: schema.json has no `ready` set yet
```

The orchestrator writes it when it decides to stop retrying; there is no attempt limit.

`[P]` marks a group with provably disjoint `files:` and no member waiting `after:` a sibling
(`specs_read(verb="parallel")`).

## The executor contract

**The orchestrator is the spec's only writer**, which keeps one file safe under parallel executors. An
executor receives:

- its task line (with `files:` / `verify:` / `pattern:`);
- `## Handoff`'s global block plus the block of its own section;
- the `docs/standards/` contracts of the subjects it touches.

The orchestrator reads the `build` set itself
(`specs_read(verb="section", spec=<id>, moment="build", scope="current")`) and distils into the task
brief any `## Design` decision that bears on it.

The executor returns a structured result: status, diff summary, `verify:` output, discoveries and
handoff deltas. The orchestrator applies it, runs `verify:` itself and commits: **whoever commits,
verifies.**

Every discovery is recorded in `## Discoveries`, and `/quenching-specs develop` resolves it in place as
`promoted: <new-slug>`, `folded: <section>` or `dismissed: <reason>`. `## Handoff` is rewritten on the
four events of [artifacts.md](.agents/quenching/references/specs-develop/artifacts.md) §`## Handoff`.

## Boundary: `specs/` vs the OKF `/docs/` bundle

- `specs/plans/` — the unit of work in flight: its problem, design and tasks. It leaves for `archive/`
  when concluded.
- `docs/standards/` — how we build (binding); `docs/concepts/` — generic understanding.

A rule a task names is written into `docs/standards/` during execution, with `authority: background`
when agreed but unproven and `current` when the spec implemented and proved it.
`/quenching-specs conclude` routes what the work revealed
([distill.md](.agents/quenching/references/specs-conclude/distill.md)).
