---
allowed-tools: Bash(cq:*), Bash(cq.cmd:*), Read, Grep, Glob, Bash(python3:*), Bash(py:*), AskUserQuestion
---

# /quenching-specs triage — rank the front, once, on one confirmation

**Input**: `$ARGUMENTS` — optionally one ID to limit the sweep; omit to rank everything in
the open (`plans`) phase.

It reads every spec in the open front, proposes ONE ordered list, and — on a single confirmation —
writes each spec's `priority` record, with the class of service and the cost of delay it drafted.

**This is the only command that ranks.** `specs_read(verb="next")` consumes what this writes; with no
`priority` anywhere its ordering falls back to age alone.

The derived stages live in
[specs-develop/spec-driven.md](.agents/quenching/references/specs-develop/spec-driven.md)
§The spec document §Derived stages; the report mold, which owns the shape of the step 2 table and
the step 6 report, in
[report-mold.md](.agents/quenching/references/specs-develop/report-mold.md)
§The report mold.

## Resolving the tool

Resolve `cq` per
[align/tool-resolution.md](.agents/quenching/references/align/tool-resolution.md)
§Resolving the tool. Branch on the **exit code** (0 ok · 1 findings · 2 refusal) and the `--json`,
never on prose.

## The record this command owns

```yaml
priority:
  level: 3
  criticality: high
  complexity: medium
  date: 2026-07-27
```

| Field | What it is | Rule |
| --- | --- | --- |
| `level` | this spec's **position in one ordered list** — 1 is next | an integer, unique across the front. This is what ranks. |
| `criticality` | a coarse word: `critical` · `high` · `medium` · `low` | the fallback that still ranks a half-filled record; `level` is the primary answer. |
| `complexity` | one of `low` · `medium` · `high` · `xhigh`, never a numeric size — see below | proposed on **every** ranked row. `low` needs concrete grounds; without them the floor is `medium` |
| `date` | when the ranking was made | stamped on every write |

The record is `writeOnce: false`: a later sweep re-ranks, and each write restamps `date`. Only this
command writes it.

**The service it drafts beside it** (spec 758): the `classOfService` key (`expedite` · `fixed-date`
· `standard` · `intangible`) and the `costOfDelay` record — `business`, `time`, `risk` on
`1 2 3 5 8 13 20`, an optional relative `size` (`xs`..`xl`), never hours. Both are proposed only
where `## Problem` or the human gives grounds — a deadline, a blocked customer, a risk named —
and left absent otherwise: `specs_read(verb="rank")` reads an absent class as `standard` and an
absent component as `missing`. A `fixed-date` proposal names its due (the spec's milestone, or a
`due` the human states).

**A place that comes from a milestone is explained, not drafted.** A spec in the scope of a
milestone not delivered ranks by the milestones' order, ahead of every spec with none, whatever its
WSJF; `rank`'s `reason` names the milestone, its position, its motive and, for a dependency, the
spec that asks for it. The Reason column carries that. `level` only moves a spec among those that
share the row's `group`; the order of the milestones themselves is `milestone-order`, the
leadership's call, outside this sweep.

**`complexity` answers a different question than `level`.** Propose it against the criterion
[spec-driven.md](.agents/quenching/references/specs-develop/spec-driven.md) §The scale
states: how much a human needs to be part of the process, from `low` (the LLM can carry it with
close to no supervision) to `xhigh` (a judgment stage joins the plan). A spec too thin to judge — a
`captured` one with a `## Problem` and no `## Proposal` — leaves this sweep carrying `medium`.

## Workflow

### 1. Read the front directly
Resolve the open front through `.agents/quenching/bin/cq specs`. A store refusal → report it and stop. Then:
```text
specs_read(verb="list", phase="plans")   # every spec in plans/: folder, derived stage, and its records
specs_read(verb="section", spec=<id>, headings="Problem")   # per spec being ranked, for the reason column
specs_read(verb="rank")   # the class, effective due, WSJF and missing components of every open spec
```
The `list` call carries each spec's folder, stage and which records exist, not their values; the `rank` call carries each spec's current `priority`, so no spec is opened to read it. Read `/docs/vision/` when present, to ground the ordering in where the repo is going rather
than in what is loudest.

Note what the table will have to explain: specs already ranked, specs whose ranking predates their
current stage, near-duplicates, and any `priority` whose shape does not match §The record this
command owns.
**Done when:** every spec in scope has been read and the anomalies are listed.

### 2. Build ONE ranking table
§The spec table, in its proposal form — the shared columns carrying each spec's **current** state,
then the four this command adds:

| Spec | Summary | Stage | Tasks | Priority | Complexity | Class · WSJF | Proposed `level` | Proposed `criticality` | Proposed `complexity` | Proposed class · cost of delay | Reason |

Rules for the table:
- **Every spec in scope gets a row** — including "stays unranked, because …".
- `level` values are **contiguous from 1** across the ranked rows.
- A spec already carrying a `priority` appears with its current value and a **stated reason** for
  any change; no reason means no change. 
- **Every ranked row proposes a `complexity`** — `medium` when the spec is too thin to judge, and
  the reason column says which of the two it is ("floored at `medium`, no `## Proposal` yet" reads
  differently from "`medium` — the pattern is proven in the tree"). `low` appears only where the
  reason names the grounds that earned it.
- `Class · WSJF` quotes `rank`'s row as it stands; the proposed class and cost of delay read
  `—` where the sweep has no grounds, and an expedite or a fixed-date proposal carries its grounds
  in the reason column.
- Anything the sweep noticed but does not rank — a near-duplicate pair, a stub going nowhere, a
  ranking whose grounds have expired — is listed **below** the table as an observation naming the
  command **and the exact argument** that would act on it, runnable as printed, outside the table's rows.
**Done when:** one table covers every spec in scope, with contiguous levels and a reason per change.

### 3. One OK
Present the table and **wait for a single confirmation**. Adjustments → adjust and re-present;
rejection → write nothing and stop. Put a choice between two orderings on a decision sheet
([questions.md](.agents/quenching/references/specs-develop/questions.md) §The four shared mechanics §1)
rather than asking it open-ended.
**Done when:** the human has approved, adjusted, or rejected the whole table.

### 4. Apply exactly what was approved
One `specs_write(verb="record")` call per approved spec, **in sequence**, through the record verb (the spec file stays as it is). On the git store each write is a local compare-and-swap on the clone's pending commit, so
writers still run one at a time; a refusal stops the sequence, and the run resumes from the refused
call (`sp-git-cas-exhausted` is re-run alone). The priorities reach the branch and the cards at the
next sync point; run `specs_external(verb="push")` after the sequence when another clone or the board needs the
ranking now:
```text
specs_write(verb="record", spec=<id1>, name="priority", fields={"level": "<n1>", "criticality": "<word1>", "complexity": "<word1>", "date": "<today>"})
specs_write(verb="record", spec=<id2>, name="priority", fields={"level": "<n2>", "criticality": "<word2>", "complexity": "<word2>", "date": "<today>"})
...
```
Then, for each approved row that proposed them, the class and the cost of delay — the record
merges, so a component not named survives:
```text
specs_write(verb="service", spec=<id1>, value="<class>")
specs_write(verb="record", spec=<id1>, name="costOfDelay", fields={"business": "<n>", "time": "<n>", "risk": "<n>", "date": "<today>"})
```
One fully-formed `priority` call per approved row — all four fields on every call, so the merge never decides a field here; the spec's own frontmatter stays out of reach.
**Done when:** each approved row is recorded through `.agents/quenching/bin/cq specs` and no unapproved row was touched.

### 5. Check
```text
specs_read(verb="validate", phase="plans")
```
That is the whole check, and it must exit 0. The ranking lives in each spec's own `priority`
record; nothing else is written and nothing goes into the `/docs/` bundle.
**Done when:** the validator is clean, or its residue is reported verbatim.

### 6. Report

```text
components_read(verb="read", path=".agents/quenching/references/specs-develop/report-mold.md", sections=["§The report mold"], rules_only=true)
```

Emit §The report mold. Two body blocks:

1. **The ranking as it now stands** — fixed. Run one tool call and quote its output verbatim
   (§Quoting a tool's own output) rather than recomposing the step 2 table in prose:
   <!-- cli: flag -->
   ```bash
   .agents/quenching/bin/cq specs next --front --table --order priority \
     --columns "spec,summary,stage,tasks,priority,complexity"
   ```
   §The spec table, the four proposal columns dropped, `Priority` and `Complexity` showing the
   values now on disk. Specs that stayed unranked keep their row, `Priority` and `Complexity` both
   reading `—`.

   **`--order priority` is required:** the default ordering leads with what is in flight.
2. **Observations** — optional, omitted whole when there are none. §The observations table, each
   row's `Recommended action` **runnable as printed**: the command with its real argument
   substituted, never a bare command name the reader has to complete.

Then §The next-step block, whose recommended line is `/quenching-specs execute <id>` for the
spec the approved ranking put first — the first thing the `priority` this just wrote decides.
**Done when:** both blocks and the next-step block are shown.

## Invariants

- Write after the single consolidated confirmation; a rejected plan applies nothing.
- A human-set `priority` changes with an explicit reason and approval; a spec the
  sweep cannot honestly place stays unranked.
- Every ranked row carries a `complexity`, floored at `medium`. `low` is a
  claim that the work can run almost unattended, so it is written where the reason names what
  earned it.
- Writes cover the `priority` record, the `classOfService` key and the `costOfDelay`
  record, with a class or a cost of delay the sweep had grounds for. This command ranks;
  develop, execute and conclude are other flows.
- Specs stay in place, checkboxes stay as they are, and `## Discoveries` lines stay unresolved.
- Completion and abandonment are the human's to declare; staleness is no evidence of either.
- **An observation's `Recommended action` is runnable as printed**: a bare
  command name, or a literal `<id>` reaching the output, is a defect.
