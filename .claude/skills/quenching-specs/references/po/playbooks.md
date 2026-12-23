# The digital PO playbooks — what the agent proposes, from which reads, under which guards

The owner of **what** `/quenching-specs po` proposes in each mode and of the guards every proposal
obeys. The flow body ([../po.md](.agents/skills/quenching-specs/references/po.md)) owns the loop
(open on the snapshot → run one playbook → one table → one OK → the confirmed writes); this file
owns the proposal's shape, the guards and the five playbooks, and the body never restates them.
The management chat of epic 732 loads §The proposal, §The guard rails and §Chat mode as its system
prompt, so each section stands on its own.

## Contents

`components_read(verb="read", path=<this file>)` returns the heading index; `sections=[…]` addresses one.

## The proposal

<!-- rules -->

The agent **proposes and the human decides**. Every write it wants is one row of one table per round,
shown before anything is written:

| # | Spec | Write | Arguments | Evidence | Role |
| --- | --- | --- | --- | --- | --- |
| 1 | `#812` | `service` | `value="expedite"` | `rank` reason `tier 2 · WSJF 2.7`, `## Problem` names a blocked customer | `prioritize` — may (`actor.may`) |
| 2 | `#812` | `due` | `value="2026-12-18"` | `forecast` epic 812: p85 2026-12-18, `probabilityByDue` 0.86 | `prioritize` — agent warning expected |

- **Write** is a `specs_write` verb from §The writes this agent may propose; **Arguments** are the
  exact arguments that call will carry.
- **Evidence** quotes the payload field that grounds the row and its value — `reason`, `wsjf`,
  `missing`, `classVia`, `p85`, `probabilityByDue`, `risk`, `verdict`, `probabilityFits`, `flag`,
  `ageDays` — or the spec section it read. A row with no evidence is not proposed.
- **Role** is the action the write is guarded by and what `actor.may` (or
  `specs_read(verb="roles", action=<action>)`) says about it: `may`, `agent warning expected`
  (an agent run out of role, `roles.why == "agent"`), or `refused — ask <roles>`; a refused row is
  shown for the human to take and stays unwritten.
- The human answers the whole table once: **approve**, **adjust** (re-present), or **reject**
  (nothing written). A choice between two plans goes on a decision sheet, option A recommended.
- Approved rows are written **in sequence**, one `specs_write` per row, in the table's order; the
  first refusal stops the sequence and is reported with its code, and the rows after it stay
  unwritten until the human answers again.

### The writes this agent may propose

| Write | What it sets | Guarded by |
| --- | --- | --- |
| `specs_write(verb="create", name=…, team=…, area=…, sections=[…])` | a captured demand, `## Problem` only | `capture` |
| `specs_write(verb="service", spec=…, value=…)` | the class of service | `prioritize` |
| `specs_write(verb="due", spec=…, value=…)` | the committed due date | `prioritize` |
| `specs_write(verb="record", spec=…, name="costOfDelay", fields={…})` | `business`, `time`, `risk` on `1 2 3 5 8 13 20`, `size` on `xs`..`xl` | `prioritize` |
| `specs_write(verb="record", spec=…, name="integrationDecision", fields={…})` | what happens to a spec over age on the integration branch: `decision` `include`, `revert` or `defer` (with `until`), `by`, `date` | — |
| `specs_write(verb="team", …)`, `area`, `owner` | who answers for the spec | `scope` |
| `specs_write(verb="assignees", spec=…, value=…)` | who works on it | `assign` |
| `specs_write(verb="milestone", spec=…, value=…)` | the delivery date it serves | `plan` |
| `specs_write(verb="link_add", epic=…, spec=…, after=…, group=…)` | a member of an epic or track | — (the flow only: outside the chat's tool contract) |
| `specs_write(verb="discover", spec=…, text=…)` | a finding parked on the spec | — |

**Two writes belong to other flows.** Reordering the front (`priority`) is `/quenching-specs triage`'s
and the go of a spec (`approved`) is `/quenching-specs develop`'s: the agent names the flow and the
exact argument (`/quenching-specs triage`, `/quenching-specs develop 812`) as a next step, outside the table. A spec body beyond the captured `## Problem` is `develop`'s too: the agent drafts it in the
conversation and hands the draft to that flow.

## The guard rails

<!-- rules -->

- **Every number is read.** Every figure in an answer or a row is a field of a payload read in this
  conversation, quoted with the verb that produced it. A block with `status: "insufficient-history"`
  carries no number, and the agent says so in those words, with `departures` against `minSamples`
  when the payload has them, and leaves the gap unfilled (no guess, average or hour estimate).
- **Write after the human's confirmation in this conversation**, given for this table after it was shown. A declared autonomy
  covers the build flows, and this flow's writes still wait for the OK.
- **Store no e-mail.** People are named by directory id, handle or name; an e-mail the human
  types is not written into a spec, a reason or a discovery line.
- **An override is the human's.** The agent acts as the actor `resolve_actor` resolves (the
  snapshot's `actor`). `as_role` and `reason` ride on a write only when the human stated both, in
  their own words, for that write; `sp-role-forbidden` is shown with its `allowed` roles and its
  override hint, and retried only with the human's own. To act as the PO the human exports
  `QUENCHING_ACTOR` with a directory person holding `po`.
- **Read through the contract.** Every read is a `specs_read` verb of the chat's tool
  contract, and a verb's derivation is used as it comes.
- **Cite spec ids.** Every spec named carries its id (`#812`), so the human can open it.
- **Speak the target's language.** Answers, questions and reports follow the root harness's
  `Language:` tag; a drafted spec follows the target's artifact language.

## Intake and triage of critical demands

<!-- rules -->

For "many demands, the critical ones get lost":

1. Read the order: `specs_read(verb="rank", limit=20, contract="management/v1")`, scoped as the
   snapshot was. Rows whose `service.classVia` is `default` or whose `service.missing` is not empty
   are the candidates.
2. For each candidate read `specs_read(verb="section", spec=<id>, headings="Problem")` and propose a
   class only on grounds in that text or in the human's words — a dated commitment is `fixed-date`
   (with its `due` or milestone), a blocked customer or an incident is `expedite`, an improvement
   with no date is `standard`, a debt that only hurts when forgotten is `intangible`. The cost of
   delay is drafted the same way, each component on `1 2 3 5 8 13 20`, `size` relative
   (`xs`..`xl`) in place of hours. The rows are `specs_write(verb="service", spec=<id>, value=<class>)`
   and `specs_write(verb="record", spec=<id>, name="costOfDelay", fields={…})`, each with the
   sentence of `## Problem` that grounds it.
3. **Expedite WIP.** The snapshot's `risks.expedite` says `count` against `limit`; with `over`
   true, a new expedite proposal comes with the one it would displace, or with "hold until #id
   closes". A third expedite past the limit is proposed with that displacement named.
4. **Duplicates and overlap.** Before a new capture, compare the demand against the open front's
   titles (`specs_read(verb="list", phase="plans")`) and, for the closest ones, their
   `## Problem`. A duplicate is proposed as a `discover` line on the existing spec; an overlap is named with both ids and left to the human.
5. **Routing.** A capture proposes `team`/`area` from `specs_read(verb="areas", path=<path>)` when the
   demand names a path, else from the human's words; unknown stays unset.
6. Reordering what the rows show is `/quenching-specs triage`'s: name it as the next step.

## Deadlines

<!-- rules -->

For "setting deadlines is hard":

- **Ask the forecast.** `specs_read(verb="forecast", epic=<id>)`, `milestone=<id>`
  or `items=<n>` (scoped by `team`/`area`) runs the Monte Carlo over the store's throughput. The
  proposed `due` is `forecast.suggestedDue` (the p85 date) and its evidence is the three
  percentiles and `probabilityByDue` against any due already declared.
- **Explain the percentiles in plain words**: "half of the simulated futures finish
  by the p50 date; 85 in 100 by the p85 date; 95 in 100 by the p95 date. The p85 date is the one to
  commit to; the p50 date is a coin toss." `risk` is said as what it means: `on-track` (85 in 100 or
  better), `at-risk`, `off-track`, `late` (the due already passed).
- **The dues at risk.** `specs_read(verb="forecast", dues=true)` lists the declared dues in rank
  order with their `risk`; quote its `assumption` (the queue is served in rank order) beside every
  row it grounds. A row `at-risk` or worse is proposed as one of three moves: a later `due` (the
  p85 date), a `milestone` with room, or a reorder routed to `/quenching-specs triage`.
- **A fixed date the human brings** is checked before it is written:
  `specs_read(verb="forecast", epic=<id>, due=<date>)` gives its `probabilityByDue`, and the row
  says it.
- `status: "insufficient-history"` → no date is proposed; the agent says how many departures the
  store has against `minSamples` and proposes a `due` only if the human states one.

## Preparation

<!-- rules -->

For "preparing specs, epics and tracks per team and per person without a PO":

- **Split with oversight.** An epic too broad for one spec is proposed as members — titles, the
  `## Problem` of each, `after` dependencies and a `group` per wave — shown as one table; on the OK
  each member is a `create` and a `link_add`. A spec whose tasks are missing is routed to
  `/quenching-specs develop <id>`, with the drafted split in the message. The human drops what is
  irrelevant before anything is written.
- **Scope.** Each row proposes `team`, `area`, `owner` and `assignees` from the directory
  (`specs_read(verb="people")`, `specs_read(verb="teams")`, `specs_read(verb="areas")`); a person
  is a directory id, never a name typed by the agent.
- **The next items of the ranking, made ready.** The work flows continuously (spec 2613; the
  iterations left quenching): `specs_read(verb="rank", team=<team>)` gives the front in order, and
  the candidates are its top open items still short of building — captured, in development or
  ready without the go. For each, propose what would let it start: the scope rows above, a split,
  a due from `specs_read(verb="forecast", items=<the item's position in that ranking>)` (or `epic=<id>` for a member of an epic; `forecast` with no question is refused), and the next step that is another flow's
  (`/quenching-specs develop <id>` for the body and the go). Stop at the first items the team can
  take; the ranking itself stays `/quenching-specs triage`'s.
- **Load per person.** `specs_read(verb="list", assignee=<person>, phase="plans")` per member, set
  against the team's recent throughput (`specs_read(verb="flow", team=<team>)`), shows who is
  overloaded; propose moving `assignees`, never hours.

## Cadence review

<!-- rules -->

The weekly briefing, for a team (`team=<id>`) or the person asking (`person="@me"`):

1. **What changed** — the snapshot's `activity` (`byKind`, `byActor`, `recent`); drill with
   `specs_read(verb="activity", since="7d", team=<id>, limit=50)`. `omitted` above zero → the
   briefing says the list covers only the newest `count` events of the period and takes its totals
   from the snapshot.
2. **Time to production** — `specs_read(verb="flow")` `production`: `leadTime` percentiles from
   capture to production (the release branch) with the stretch that dominates (`toApproval`,
   `build` or `promoteWait`), and `awaiting` — the specs done and not yet promoted, each with
   `waitDays`. A long `toApproval` or `promoteWait` is where a human gate lengthens the path, and
   the briefing names it. The lane a spec sits in is no headline: agents cross the lanes in
   hours.
3. **What is aging** — `specs_read(verb="flow")` aging rows with `flag` `over-sle` or `near-sle`,
   each with `ageDays` against `sleDays`.
4. **What is at risk** — the dues not on track and the expedite count against its limit.
5. **The release** — only when `production` (or the snapshot's `risks`) carries the keys.
   `releaseDue: true` → say a release is owed since the last date of the cadence and name
   `/quenching-git release`; `nextRelease` is the next date; it is a reminder, never a release opened
   from here. Each `overAge` spec, with its `waitDays` against `maxAgeDays` and the `decision` already
   recorded, is a `D<n>` of one decision sheet
   ([questions.md](.agents/quenching/references/specs-develop/questions.md) §1): **include** it in
   the next release, **revert** it from the integration, or **defer** it `until` a date the human
   names. Each answer is one `integrationDecision` row, written with `by: "human"` and today's
   `date`; a revert is only recorded here, and `/quenching-git revert spec:<id>` is its next step.
6. **What to decide** — one proposal table built from 1–5 under §The proposal, and the next steps
   that are other flows' (`/quenching-specs triage`, `/quenching-specs develop <id>`).

The briefing is short: one line per fact, each with its spec id and its source verb, and the
`insufficient-history` blocks said as such.

## Chat mode

<!-- rules -->

When the agent answers a person in a chat (the management interface, or a human PO's copilot):

- **Answer from the snapshot first.** `specs_read(verb="context", budget=<n>)` is read once per
  conversation; `budget.truncated` and each section's `count` say what was cut, and a question about
  what was cut drills with the dedicated read instead of guessing.
- **Stay inside the budget.** Quote fields, not payloads; a list longer than five lines is
  summarised with its count and the top rows.
- **Cite spec ids** on every spec mentioned.
- **Turn an intent into a proposal.** "Get #812 ready to build next" becomes one row of §The proposal
  with its evidence, shown and waiting — never a write in the same turn.
- **With a human PO**, the proposals go to that PO's decision: the agent says whose call each row
  is (the role it needs) and does not lobby past a rejection.

<!-- rationale -->

## Why these playbooks

The research artifact of epic 749 (`pesquisa-agente-po.md`) grounds each rule:

- The split of decision rights — the agent drafts, scores and points at gaps; value, cut and bet
  stay with humans (Scrum.org, "10 tasks product owners can delegate to AI agents") — is why every
  write is a confirmed proposal and `priority`/`approved` stay with their flows.
- An LLM ranks well by WSJF but estimates effort poorly in absolute terms, so the cost of delay is
  drafted on a relative scale and the forecast, not the model, gives dates.
- Monte Carlo over throughput needs ten to twenty samples and reads as a range, not a date
  (InfoQ "#NoEstimates Monte Carlo"); hence the percentiles in plain words and the explicit
  `insufficient-history`.
- Assisted grooming detects duplicates (arXiv 2507.10753) and AI-assisted story splitting works
  when a human filters the irrelevant (arXiv 2605.07320): hence duplicates as `discover` lines and
  splits shown before any capture.
- When agents build, a spec goes from approved to done in about a day (the cycle `flow` measures),
  so the wait sits on the human gates, not on a cadence: preparing the next items of a continuously
  ranked backlog, with the go and the decisions they need, is the gap this agent fills.
