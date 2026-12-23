# Composing and refining — what `develop` asks, and how

What `/quenching-specs develop` asks and when each stage stops. **Compose** fills what is missing
until the spec is `ready`. **Refine** argues with the composed spec and may rewrite anything in it.

## Contents

`components_read(verb="read", path=<this file>)` returns the heading index; `sections=[…]` addresses one.

## The pass — what runs, and in what order

| # | Stage | Runs when | What it asks |
| --- | --- | --- | --- |
| 0 | [discoveries](#discoveries) | `## Discoveries` holds a line nobody resolved | what did execution find that this spec has not absorbed? |
| 1 | [compose](#compose) | the spec is not yet `ready` | what is this, and what has nobody answered yet? |
| 2 | [refine](#refine) | a signal fired, the human asked, or the spec was already `ready` | is this the right thing to build at all? |
| 3 | [approval](#approval--the-close-and-its-recommendation) | always | does this spec get a go, and what happens to it next? |

The order is fixed: an argument about a spec needs its tasks, impact and validation on the page.

`specs_read(verb="status", spec=<id>)` says where composing starts:

| Derived stage | What compose has left to do |
| --- | --- |
| `captured` | give the problem a shape, then close the ten-section ready set |
| `proposed` · `designed` · `refined` | close what is still missing or malformed |
| `ready` · `approved` · `executing` | nothing, so the invocation is a refine request |

## The four shared mechanics

Every stage of the pass obeys all four.

### 1. Grouped by dependency, asked on a decision sheet, and every question carries a recommendation

**A question travels with the ones whose answers cannot change it.** Put every independent decision
open at that moment on one **decision sheet**, with no cap. A question whose content depends on an
earlier answer waits for the next sheet and is written after that answer.

**Every question put to the human is a decision sheet, delivered as a sequence of questions.** A
pending item, a next step the human must choose or run, an owner decision and a discovery that asks
for a resolution are each a `D<n>` of the sheet; what is only information stays in the report. Each
option carries **one line of impact**. Option A is the recommendation, marked as recommended, with
its reasoning in its own text.

**Delivery: the client's question tool where it exists** — `AskUserQuestion` in Claude Code,
`question` in OpenCode.

1. Print the context in prose: one `### D<n> — <title>` per decision with how it is today and why it
   matters, then a "what I fix without asking, unless you veto" block with the evidence of each
   correction.
2. Call the tool: one question per `Dn`, in order, the recommended option first and marked
   "(Recommended)". Use consecutive calls when the sheet is larger than one call takes.
3. Name a decision that depends on an earlier answer as waiting, and ask it after that answer.

**The fallback is the same sheet in prose**, when the client has no question tool or the call is
refused, fails or is dismissed. It opens with the reply format (`D1 A · D2 A …`, free corrections may
follow), lists under each `### D<n>` the options `A (recommended)` / `B` / `C` with their impact
line, declares the dependencies and closes on the veto block. **The sheet ends the turn**: wait for
the reply.

When the reply leaves a `Dn` unresolved or ambiguous, ask that `Dn` again.

**Labels follow the declared conversation language.** In pt-BR: `A (recomendada)`, "(Recomendada)",
"O que corrijo sem pedir, salvo se você vetar".

**A sub-agent without a question tool** returns `STATE: blocked` with `NOTE: needs-human:` carrying
the sheet, and the conductor presents it. **A sub-agent that holds one** asks through it, with the
context in each question's text and option descriptions, because that call is its only channel to the
human.

| Stage | Shape | Why |
| --- | --- | --- |
| [discoveries](#discoveries) | grouped | every line is independent and takes the same three resolutions |
| [compose](#compose) | sequential to shape, grouped to close | what is wrong decides which shapes are worth tabling; after that the headings do not move one another |
| [refine](#refine) | grouped, unless dependent | independent criticisms (and premortem stories) share one sheet; only one whose answer rewrites the next waits for the following sheet |
| [end of a spec](#the-residual-sheet) | grouped | what a run leaves behind is a set of independent items, each with its own next command |

**The independence criterion (refine).** Two criticisms are independent when no possible answer to
one changes the other's text, remedy or existence. Every independent criticism open at that moment
goes on one sheet, one `D<n>` each, the remedy as option A. A criticism whose answer rewrites the
next (a switch of approach from the alternatives lens rewrites the scope critique) is dependent: it
waits for the next sheet and is named as pending. Before the sheet, narrate which criticisms were
grouped, which waits, and why.

> **Weak** — "What should the failure budget be?"
> **Strong** — "### D1 — Failure budget. **A (recommended):** five attempts before a task is
> declared blocked: enough to absorb a flaky test or a missing import, short enough that a
> genuinely wrong approach stops burning tokens. **B:** three, if this suite is slow enough that
> five costs too much."

### 2. Accumulate; apply in ONE edit per pass

Keep a running list of `(question, answer, target section)` across the stages and write it once, as a
single narrated edit: later answers revise earlier ones, and refine revises what compose drafted.
Invoking the command authorizes the edit, so the narration asks for no confirmation.
`specs_write(verb="section_write", spec=<id>, sections=[…])` lands every heading as one write or none.

### 3. A declared stop condition

Each stage states below when it is done. Announce the stages and their stop conditions when the pass
starts, and honour them. A stage also stops when:

- the human calls it: go to the consolidated edit with what was accumulated;
- two consecutive answers change nothing about the spec: say so;
- the next question would read the same against any spec: drop it.

### 4. Every answer names the section it lands in

Record the canonical section of each answer as it arrives; that mapping is the consolidated edit. An
answer that maps to no section is out of scope: park it as a discovery or drop it.

## The residual sheet

**At the end of a specs flow, every residual item that asks the human for an action or a decision
reaches them as the §1 decision sheet.** The end of a flow is any terminal report of
`/quenching-specs execute` (finished or paused), `/quenching-specs conclude`, `orchestrate`,
`autopilot` and the router's §Declared autonomy. The residuals are:

- an open `tension:` in `## Discoveries`, a `decision:` that changed scope or a contract and asks to
  be ratified, a `declined:` that leaves a cost behind;
- a blocked task, a residual `## Open Decisions` entry, a `## Outcome` still missing;
- a PR waiting for its merge, a post-merge step still owed (`/quenching-git cleanup`, a `needs-human`
  row of the reconcile), a target acceptance `not performed`;
- a spec the sweep captured that waits for a go;
- the next step itself, where the report leaves the human to choose or run it.

Each one is a `D<n>` of the §1 sheet: the context in one or two lines, the recommended choice as
**option A**, and **the exact next command** of each option, runnable as printed with the real id. The
block's literal shape is `report-mold.md` §The residual sheet. An item that asks nothing of the human
stays in the block that already reports it.

**Who cannot ask returns the sheet already shaped**, one line per item, labels in the conversation
language, and the conductor presents those lines as one sheet:
`NOTE: needs-human: D1 <question> | A (recommended): <option> — <why> | B: <option> | next: <exact command>`.
**Under `autonomous`** the final report carries the sheet ready and the run continues without an
answer; the human answers when they read it.

## Who answers, and who is argued with — the calculated pass

Before asking anything, list the decisions the execution will need and classify each:

- **resolved by evidence** — the spec, the codebase, the `/docs/standards/` its `## Impact` declares
  or `/docs/glossary.md` answer it;
- **dependent on the human** — appetite, a policy, a direction no evidence settles;
- **very costly to undo** — irreversible, or of wide blast radius. The human confirms these.

`priority.complexity` records the depth last reached
([spec-driven.md](.agents/quenching/references/specs-develop/spec-driven.md) §The scale) and informs
the calculation. Absent reads as `high`.

| Calculation | Track | Who answers | Stamp |
| --- | --- | --- | --- |
| no decision depends on the human | **simple** | the session, from evidence, after **announcing** what it will do | `name="approved", by="session"` |
| at least one decision depends on the human | **complex** | the session asks **in batches**, one round at a time, then decides | `name="approved", by="human-in-context"` |
| `autonomous` declared | **declared autonomy** | the session, from evidence | `name="approved", by="orchestrator-forced"` |

Every stage asks its full set of questions on the complex track; the simple track asks none and announces. On the complex track, draft the answer
first and put the draft to the human: *"here is what I would write for `## Out of Scope`; is the
boundary right?"*

Without an answer in evidence, the simple track and declared autonomy write an `## Open Decisions`
line with **how it will be decided**. A confident sentence with no evidence behind it is the failure
to watch for here. Write one line per assumption under `### Assumptions` in `## Design`, naming the
section that depends on it.

**Refine runs by concrete need**: a signal of §Refine, or the human's ask. Declared autonomy skips
it, because refining can change the proposal and that is the human's. Name the lens applied in the
report; `refined.mode` records only `compose` or `refine`.

## Compose

**Runs when** the spec is not yet `ready`. **Goal:** a spec worth building: a shape where there was
only a problem, and the ten-section ready set closed. Compose fills what is absent and sharpens what
is thin; what a human already settled stays, and reopening it is §Refine's.

The `sections` and `ready` fields of the status payload already name every absent or malformed
heading: work from them.

### Giving the problem a shape

Where `## Proposal` is absent or empty. The dependency sweep comes first (§Gathering the evidence).
Then read the problem against the code, roughly in this order:

- **What is actually wrong.** Does `## Problem` describe a symptom or a cause? What does the code do
  today?
- **Why now.** What changed, or what does waiting cost? Without an answer, the spec stays in
  `plans/`, and saying so is a result.
- **The shape.** Two to four genuinely different shapes in a table: approach, cost, benefit, what it
  forecloses. Recommend one.
- **The boundary.** The nearest thing someone will mistake for in-scope goes to `## Out of Scope`.
- **What would make this not worth doing.**

A diagram of the current and proposed flow often replaces several of these questions.

**Lands in** `## Proposal`, `## Out of Scope`, and `## Design` / `## Alternatives Considered` when
the table produced a real comparison. **Only a human answers** *why now* and *what would make this
not worth doing*, unless `## Problem` already does: they put the spec on the complex track, and on
declared autonomy they go to `## Open Decisions`.

### Closing the ready set

Ask what the gap itself raises, in the spec's own terms:

- a `- none` with no reason: is it a decision or an omission?
- `## Out of Scope` absent: what was ruled out, and what is the nearest in-scope lookalike?
- `## Validation` absent or vague: what exact command proves this worked, and what must it print?
- `## Impact` declares a standard no task names, or a task writes a doc `## Impact` left out;
- a task whose completion nobody could judge ("improve error handling");
- a task that depends on a later one;
- a term used in a sense the glossary does not have.

Then settle three execution options per task. `/quenching-specs execute` takes them only when they
are declared here:

- **`[P]`** on task groups whose `files:` are provably disjoint; unmarked groups run serially
  ([spec-driven.md](spec-driven.md) §`## Tasks` and the `[!]` blocked marker);
- **`files:`** on every delegable task: it permits handing the task to a sub-agent, and `[P]`;
- **`pattern:`** where an existing file is worth imitating: one path beats three paragraphs.

Last, settle the `verification` policy ([spec-driven.md](spec-driven.md) §Frontmatter) and the
`### Standards this spec will write into docs/standards/` list under `## Impact`. **Only a human
answers** the policy: on the simple track and on declared autonomy, leave it undeclared and the
default stands.

**Stop when** every gate section is answered with content or a reasoned `- none`, every task has a
judgeable completion, every `## Impact` path is covered, and the human would recognise the spec as
their idea. `specs_read(verb="parallel")` proves the `[P]` groups when the edit lands.

## Refine

**Runs when** a signal fires, a human asks, or the spec was already `ready` when develop was invoked, outside declared autonomy. **Goal:** make the spec
survive the argument, or change it. Refine may rewrite anything: cut the scope, convert a risk,
re-table the alternatives. It **proposes** a change to `## Proposal`, and the human decides it.

A spec that reached refine without a `### Mapa de dependências` gets the sweep first (§Gathering the
evidence). When compose ran in the same pass, refine rewrites the draft and both land in one edit.

### The signals — which lenses fire, and what the close recommends

| Signal | Lens it fires |
| --- | --- |
| `## Alternatives Considered` is absent, empty, or records one option | alternatives |
| the spec is large, reaches into product code, contradicts itself or its evidence, or `## Impact` declares an uncovered standard | critique |
| the spec is irreversible or of wide blast radius: a migration, a rename across the repo, a release | premortem |

A spec that fires two gets both, in this order. With no signal, the close recommends approving, and
says so.

### Lens: alternatives

Generate **two to four approaches that differ in shape, not in parameter**, each stated as its
strongest advocate would. Consider the three almost always available: **do nothing**, **the smallest
thing that could work**, and **buy or borrow instead of build**.

Table approach, cost, benefit and what it forecloses, recommend one, and ask: does the spec keep its
approach, or switch?

Lands in `## Alternatives Considered`, **with the rejected ones and why they lost**. A switch also
rewrites `## Proposal` and every section the old one reached.

### Lens: critique

Assume the spec is wrong and find where:

- **The premise.** What is the evidence that anyone has this problem?
- **Scope inflation.** Which part of `## Proposal` does not follow from `## Problem`?
- **Cheaper paths.** What buys 80% of the benefit for 20% of the change?
- **Contradiction with a binding contract.** Which `docs/standards/` doc and line does a task
  violate?
- **Permanent cost.** What does this add forever, and is the benefit recurring?
- **Reversibility.** What does undoing it in a month cost?
- **The load-bearing assumption.** Which unstated assumption, if false, invalidates the spec?

**Every criticism carries a remedy**: cut it, defer it, shrink it, or accept it with a reason. Where
the remedy trades scope for risk, the human chooses.

Lands in `## Out of Scope` (a cut taken), `## Open Decisions` (needs evidence), or the section the
remedy rewrites.

### Lens: premortem — for the irreversible

State the frame: *"It is three months from now. This spec was built and it went badly. What
happened?"* Write the failure stories from the spec's own content, covering at least: what broke for
a user; what half-landed and left an inconsistent state; what the spec assumed about existing code
that was not true; what the tasks did not cover; who could not use the result. For each: how likely,
how bad, and **how it is detected**.

Convert every story into one of: a **mitigation task**; a **risk with a named mitigation**; an
**accepted risk** with its reason; a **scope cut**. Drop a story that converts into nothing, and say
so.

**Stop when** every criticism is answered, every failure story converted, the alternatives table
exists and the human has chosen, and the biggest remaining risk is one they accepted.

## Surface refinement

The pass plans the process surface together with the spec's objective; both land in `## Tasks`.

**Runs only on explicit input**: the human asks ("refine the workflow too", "change the process
alongside the objective") or passes `--with-surface`.

**It plans; `/quenching-specs execute` writes.** Each surface file is a task with its own commit and
`verify:`, so the pass follows the doctrine it is changing.

List every process-surface opportunity found while forming the objective: a workflow, a skill, a
reference, their structure or an automation. Each becomes a task of the group or one
`## Discoveries` line.

| Contract | Required shape |
| --- | --- |
| Position | `### 1. Process surface` is the FIRST group of `## Tasks`, ahead of the tasks that rely on the new behaviour |
| Items | every item carries `files:` and `verify:`; `files:` names the paths of the `Process surface this spec expects to touch` list under `## Impact` ([artifacts.md](artifacts.md)), in the grammar of [spec-driven.md](spec-driven.md) §`## Tasks` |
| Coverage | a task of the group names every path of that list |
| Order | serial: the tasks share the surface, so no `[P]` crosses the group |

**The research profile.** Where the plan needs current practice, delegate to a read-only sub-agent
granted `Read`, `Grep`, `Glob`, `WebSearch`, `WebFetch` and nothing that writes or runs a shell. It
returns one table: source URL, publication date (`undated` when none), retrieval date, the claim, and
what it would change in this spec. A claim without the three source facts is dropped. The pass
chooses the alternative and cites the row in `## Alternatives Considered` or `## Design`. A web
source supports an alternative or a rationale; a binding rule needs more than that
(`.agents/quenching/references/align/evidence-doctrine.md` §3). A target with its own profile under
`docs/standards/automation/agents.md` §The research profile uses that grant.

**Stop when** every declared surface path is named by a task carrying `files:` and `verify:`,
`specs_read(verb="parallel", spec=<id>)` exits 0, and nothing outside the spec was
written.

## Discoveries

**Park the process surface, always.** When a reading shows that the workflow, a skill, a reference,
the structure or an automation around the spec is the constraint, add ONE `## Discoveries` line with
`path:line` and the consequence, on every track. A cost finding also carries a counted figure
(tokens, round trips or whole-file reads) read from `components_read(verb="session_context")` or
`components_read(verb="session_cost")` with this session's id as `transcript=`; without the id, leave
the figure out.

**The stage runs when** a line has no resolution. Ask about every such line on one decision sheet, one
`Dn` per line, and resolve it **in place**:

```markdown
- the rate limiter double-counts retries -> promoted: fix-retry-accounting
- the config loader is slow on cold start -> dismissed: acceptable, runs once
```

| Resolution | When | What it takes |
| --- | --- | --- |
| `promoted: <id>` | it is work someone will do, and no open spec holds it (`specs_read(verb="list")` first) | the human's yes, one `specs_write(verb="create")`, and the ID written back |
| `folded: <section>` | it changes THIS spec | the answer lands in that section in the same edit |
| `dismissed: <reason>` | it is real but not worth acting on, or another spec covers it (`already covered by {id}`) | a specific reason |

On the simple track and on declared autonomy, evidence supports `folded:` and `dismissed:` only. A
line that needs `promoted:` stays open, and the report says so.

**Stop when** every line carries a resolution, or is reported as waiting for the human.

## Approval — the close, and its recommendation

**Runs** always, last. It writes one record and no section. **Goal:** settle **that this spec may be
built**, and say what should happen to it next.

Show what the spec now commits to: the proposal in one line, the task count, the `verification`
policy in force, the declared `docs/standards/` paths, and the biggest accepted risk. No token-budget
check precedes approval; splitting a spec is a scope judgment of §Refine's signals.

**On the complex track, the screen recommends**: option A is the move the signals argue for, with the
signal in its text.

| Recommendation | When | What choosing it does |
| --- | --- | --- |
| **Approve** | no signal fired, or refine already ran: name what it settled | `specs_write(verb="record", spec=<id>, name="approved", by="human-in-context")`; the choice is the go, so nothing asks again |
| **Refine** | a scope or critique signal fired | re-enters at refine with the lens the signal names, restamping `complexity` if the depth grew |
| **Refine with the premortem** | the spec is irreversible | same, premortem lens |
| **Stop here** | the human wants to wait | stamps nothing, and the report says what is open |

**On the simple track there is no screen**: the session stamps `by="session"`, or
`by="orchestrator-forced"` under `autonomous`. The human reviews at the spec's URL, announced at the
start and repeated in the report.

A spec left unapproved is still buildable: `execute` asks inline and stamps.

**Stop when** the record carries both a `date` and a `by`, or the human stopped the pass.

## Gathering the evidence — economically, and delegated

Read code and `docs/` per
[align/evidence-doctrine.md](.agents/quenching/references/align/evidence-doctrine.md): the aggregate
a `grep`, `gh` or `cq` call produces, and `components_read(verb="read", path=<path>,
sections=["§X"])` for a markdown file. A reading that exposes a constraint of the process surface is
parked on the spot (§Discoveries).

**The dependency sweep** runs **once per spec, at the pass's open**, whatever its size: a spec looks
small while nobody has read its dependencies. It returns **one table**: every file the proposal's
area touches or is touched by, and what breaks or goes orphaned if it changes. For each behavior the
proposal changes or inverts (an output, an error message, a default, a refusal), it also greps the
tests for the assertions on the old behavior. Every test found is a row and a `files:` entry of the
task that changes the contract, because `## Tasks` is append-only after `approved`. The orchestrator
writes the table, **dated**, as `### Mapa de dependências` under `## Design`.

Its sub-agent runs the **wider** profile: everything but `Edit`, `Write`, `NotebookEdit` and `Agent`,
with `Bash` included for the aggregates. An executor without a `Task` tool runs the sweep inline
under the same profile, and the map's date line says `(varredura inline: executor sem Task)`.

**Compose and refine** may delegate a reading to a sub-agent on the **narrower** profile (`Read`,
`Grep`, `Glob`), which returns one compact table and a *not checked here* list. For a spec of two
files, read them here.

| Stage | What it is asked for |
| --- | --- |
| refine | candidate whole-shape alternatives, each with cost, benefit and what it forecloses |
| refine | contradictions with a binding contract — the `docs/standards/` doc and the line |
| compose | terms the spec uses in a sense `glossary.md` does not |
| compose | `## Impact` paths no `## Tasks` item names, and tasks naming paths `## Impact` left out |

What a sub-agent returns is material for the orchestrator, which keeps every question, write and
confirmation.

## Recording the pass

`refined: {mode, date}` records that the spec was really interrogated, which nobody can infer from
its sections. Stamp it when one of these ran, with the **deepest** mode reached; a later pass
restamps it:

| Stage | `mode` |
| --- | --- |
| compose, on any track: answering from evidence is an interrogation | `compose` |
| refine | `refine` |

Discoveries and approval stamp nothing here.

**`approved` always carries `by`**, and it says whose word it was. A record without `by` reads as
`human`:

| `by` | Whose go |
| --- | --- |
| `human-in-context` | a person's, given in this conversation: the closing screen's Approve, or `execute`'s inline yes |
| `human` | a person's, confirmed by the client itself (the MCP elicitation, the CLI or the portal) |
| `session` | the session's own, on the simple track |
| `orchestrator-forced` | a declared-autonomy pass's |
| `low-gear` | historical, read on older specs |
