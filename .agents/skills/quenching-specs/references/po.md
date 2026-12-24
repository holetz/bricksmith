---
allowed-tools: Bash(cq:*), Bash(cq.cmd:*), AskUserQuestion
---

# /quenching-specs po — the digital PO agent: it proposes, the human decides

**Input**: `$ARGUMENTS` — an optional mode (`intake`, `deadlines`, `prepare`, `review`, `news`, `chat`),
an optional scope (`--team <id>` or `--person <id|@me>`), then the request in the human's words.

A conversational recommender over the management model, for a project with no PO and, later, as a
human PO's copilot and the engine of the management interface's chat. It reads the backlog through
the management contract, and every write it wants is a **proposal** the human confirms in this
conversation: the class of service and the cost of delay of a critical demand, a due from the
forecast, a split into members, a scope, the next items of the ranking made ready to build.

**It proposes.** Reordering the front is `/quenching-specs triage`'s, the go of a
spec is `/quenching-specs develop`'s, and building is `/quenching-specs execute`'s; this flow names
them as next steps, with the exact argument.

The proposal's shape, the guard rails and the six playbooks live in
[po/playbooks.md](.agents/skills/quenching-specs/references/po/playbooks.md), loaded by section:

```text
components_read(verb="read", path=".agents/skills/quenching-specs/references/po/playbooks.md", sections=["§The proposal", "§The guard rails"])
```

## Resolving the tool

Resolve `cq` per
[align/tool-resolution.md](.agents/quenching/references/align/tool-resolution.md)
§Resolving the tool. Branch on the **exit code** (0 ok · 1 findings · 2 refusal) and the payload. Every read is a `specs_read` verb of the chat's tool contract and every write a
`specs_write` verb (`/docs/standards/workflows/management-model.md` §The chat context and the
management tools); the flow opens no file.

## Workflow

### 1. Open on the snapshot
Load §The proposal and §The guard rails (the call above), then read the project once, scoped as
the input asked:

```text
specs_read(verb="context", team=<team>, person=<person>, budget=4000, contract="management/v1")
```

Note `actor` (who the agent acts as, its `roles`, `agent`, `may` and `mayNot`), `budget.truncated`
and every section's `count`, so a later answer knows what the snapshot cut. An unknown person or
`@me` with no actor refuses `sp-unknown-person`: say so and ask who the human is, rather than
reading unscoped. An empty directory (`actor.id` null and no `teams`) is said once: every role
column will read "no directory".
**Done when:** the snapshot is in hand, and what it cut and who the agent acts as are known.

### 2. Pick the playbook
The mode in the input picks it; with none, the request's words do:

| Mode | Playbook section | Picked when |
| --- | --- | --- |
| `intake` | §Intake and triage of critical demands | a new demand, "what is critical", an expedite, a duplicate |
| `deadlines` | §Deadlines | a date to set, "when will it be done", a due at risk |
| `prepare` | §Preparation | an epic to split, a track per team or per person, the next items of the ranking to make ready, who is overloaded |
| `review` | §What is new for you, then §Cadence review | a weekly review, a briefing, "what changed" |
| `news` | §What is new for you | a daily pass, "what is new", "what came in" |
| `chat` | §Chat mode | a question about the project, with no write asked |

A request that fits two is asked on a decision sheet
([questions.md](.agents/quenching/references/specs-develop/questions.md) §The four shared mechanics
§1), option A recommended. Load the chosen section, the row's own heading in place of
§Deadlines:

```text
components_read(verb="read", path=".agents/skills/quenching-specs/references/po/playbooks.md", sections=["§Deadlines"])
```
**Done when:** the playbook of exactly one mode is loaded (`review` loads its two).

### 3. Run the playbook's reads
Run the reads the playbook names, drilling from the snapshot with the dedicated verb (a verb's derivation is used as it comes). Every number kept for the answer is a payload field, noted with
the verb it came from; a block with `status: "insufficient-history"` is kept as that status, with no
number.
**Done when:** every read the playbook names has run, and every figure in hand has its source.

### 4. Answer, and propose
Answer the question first, in the conversation language the root harness declares, citing each
spec by id. Then, when the playbook found something to change, show one table under §The proposal,
every row with its evidence and its role column; the flows that own what this agent may not write
follow as next steps. A `chat` with nothing to change ends here.
**Done when:** the answer is given, and the proposal table (or "nothing to propose") is shown.

### 5. One OK
Wait for the human's single answer on the whole table: approve, adjust (adjust and re-present), or
reject (write nothing and stop). An `as_role` and its `reason` join a row only when the human
stated both for it.
**Done when:** the human approved, adjusted or rejected the table; silence is not an answer.

### 6. Write exactly what was approved
One `specs_write` per approved row, in the table's order, with exactly the arguments shown;
placement rows go together in one `place` call. Branch
on each exit: 0 → the next row, and a `roles` warning on the payload is quoted in the report; 2 →
stop the sequence and report the code (`sp-role-forbidden` with its `allowed` roles and the
override hint; an `as_role` joins a retry only when the human gave it). On the git store the writes
land in the clone's pending commit and reach the branch at the next sync point
(`specs_external(verb="push")`), which this flow does not run.
**Done when:** every approved row is written or the first refusal is reported, and no unapproved
row was touched.

### 7. Report
One short report in the conversation language: what was answered, each row written (spec id,
verb, value), each row refused or left, every `insufficient-history` met, and the next steps
(`/quenching-specs triage`, `/quenching-specs develop <id>`) with their arguments.
**Done when:** the report is shown.

## Invariants

- The human's OK on the table that shows the write comes first, and a write is a row that table showed; §What is new for you adds two that follow the answer: a reply in the person's words and the read mark of what was shown and replied.
- Every number comes from a payload of this conversation; `insufficient-history` is said as such.
- `priority` and `approved` belong to `triage` and `develop`; `execute`, `conclude`, a push and a merge are other flows'.
- A write carries no e-mail and no override the human did not state.
