---
allowed-tools: Bash(cq:*), Bash(cq.cmd:*), Bash(git:*), Bash, Read, Grep, Glob, Agent, Task, TaskStop, SendMessage
---

# /quenching-specs autopilot — one round of improvement; more only on request

**Input**: `$ARGUMENTS` — no flag runs **ONE round** (steps 1–8) and stops. `--until-dry` repeats
rounds until the queue runs dry; `--until <date-time with offset>` (e.g. `2026-10-09T07:00-03:00`)
repeats them until the deadline (and stops at a dry queue). `--max-workers <n>` sets the worker ceiling, within 1–8; without it the ceiling is `shared.autonomy.maxWorkers` (default **3**), a valid flag wins over the key, and a value outside 1–8 is ignored and named in the final report. `--max-launches <n>` sets the
launch ceiling; without it the ceiling is `shared.autonomy.maxLaunches` from `config_read(verb="show", effective=true)`
(default **40**, provisional: fixed after the human reads the measurement of the last three runs), and the flag wins over the key. `--max-tree-tokens <n>` sets an opt-in ceiling on the tokens measured per
model across the tree, with **no default**: without it nothing is read or compared. Optionally focus areas as in `/quenching-specs improve`.
A declared epic id or `milestone:<id>` (a numeric id is always a spec) scopes the run to that set.
Typed by the human: **the invocation is the human's delegation** for the whole run, and it authorizes every
forced execution, push, PR and merge below.

This session is the **conductor**. It decides as the owner's delegate, keeps summaries, and
delegates the building: reading, mapping, building and reviewing are agents
(`quenching-spec-scout`, `quenching-spec-orchestrator` or, in economy mode, the spec-runner/spec-verifier pair with this session publishing, and the read-only opus
`quenching-spec-reviewer`, which this conductor launches at step 6). Decomposition is a step of develop, run in this session. The spec-orchestrator's protocol (waves, workers, spec-verifier, acceptance, publication) lives in
`agents/spec-orchestrator.md`.

**Why `Bash` is unrestricted here.** Step 1 and step 7 run the gate the target's root harness
declares in its operating section (`AGENTS.md`; legacy `CLAUDE.md`), whose command no fixed grant can name. Other commands are `cq` or `git`.

## Invariants

- **Forced decisions.** A decision that **widens** a grant or a surface that executes code (hooks,
  scripts, CI, `allowed-tools`, an agent's `tools:`), or that chooses between designs of this
  autonomous protocol itself, goes to the run's epic
  "decide with the human" (one per run, created on first need) and the round continues without
  it. **Narrowing** a grant is not widening it.
- **Relevance over activity.** A spec enters the run with evidence (`path:line`, a command's
  output, a measurement) and a concrete consequence, the bar of `/quenching-specs improve`. With nothing left to polish, the round ends.
- **Findings become specs.** What the correctness review finds is a spec of the
  next round, and the conductor leaves `<base>` to the workers.
- **A rule born of an incident follows the order of the criterion** (`components-command-new/doctrine.md` §The destination of a directive): code that refuses first, then an edit of the rule that already exists, then a higher effort, and a new line last. The spec a finding creates names which of the four it takes.
- **Liveness.** A worker with no activity for more than **20 min** (its transcript's mtime) and no
  live child process is stopped with `TaskStop` and relaunched **once**. `shared.autonomy.livenessMinutes` replaces the 20 minutes when set. A stall is a claim about
  the present: right before `TaskStop`, read the mtime and the child check **again**, stop when the second reading still shows the stall, and write both readings (time, mtime, child
  present) in the round record beside the relaunch. A second stall goes to the
  final report.
- **Git is read-only for every agent this session briefs, except the orchestrator's workers.**
  Each brief forbids the destructive git verbs (`stash`, `checkout`, `reset`, `rebase`, `clean`, `commit --amend`, force-push). After every agent returns, audit `git status --short`,
  `git stash list` and `git worktree list`; any change is reported and left as found.
- **Cost.** At most `maxWorkers` workers at a time (`--max-workers <n>` within 1–8, else `shared.autonomy.maxWorkers`, default 3; a valid flag wins over the key, one outside 1–8 is ignored and named in the report); each brief ≤ 1,500 characters, each return ≤ 800 words.
  Wait for completion notifications. One correctness review per epic. The conductor reads summaries.
- **The launch ceiling binds the whole tree.** Every `Agent`/`Task` launched in the run counts —
  children, grandchildren reported by returns, Liveness relaunches and follow-ups — in the
  `launches` field of the round record. Before each launch the conductor compares it with
  `--max-launches`; at the ceiling it admits nothing more, writes the record (`open`, next step)
  and reports `continue`. The count covers what the conductor and the returned reports show; what
  is in flight is declared `not measured`.
- **The tree-token ceiling is opt-in and per model.** With `--max-tree-tokens <n>`, before each
  launch the conductor reads `components_read(verb="session_cost")` with `transcript=<session id>` (`<session id>`: `$OPENCODE_SESSION_ID`, else `$CLAUDE_CODE_SESSION_ID`; neither set → not measured, and the report says so) and
  compares, per model, the measured tokens (`input + cacheRead + cacheWrite + output` of that
  model's `byModel` row) with `<n>`, one tier at a time. A model already at the ceiling, or with no
  margin (its measured total plus the largest measured total of a single agent of that model in the
  tree reaches `<n>`; with no agent measured, only the raw ceiling counts), admits nothing more: the
  conductor writes the record (`open`, next step) and reports `continue`. What is in flight or
  unmeasured is declared.
- **A `budget:` continue is relaunched.** When the orchestrator returns `continue`
  with `NOTE: budget: …` (its own conductor budget, measured between waves), the conductor launches it again in a fresh context on the same epic. The
  relaunch counts in `launches` and is not a failure, but needs progress: at least one more spec
  `done` or `merged` than at the previous return. Without progress the epic goes to the report as
  `needs-human`.
- **A `needs-human:` already answered is RESUMED.** Keep the `agentId` every
  `Agent`/`Task` result returns. When an orchestrator (or, in economy mode, a `spec-runner`) returns
  `blocked` with `NOTE: needs-human: …` and the question is answered — by the human, or by this
  session as the delegated owner — write the answer as a dated bullet in the epic's `## Design`
  first (step 4's read, append, write), then hand it back to the SAME agent with
  `SendMessage({to: <agentId>})`, naming the epic and the bullet: the transcript is still warm. **The
  window is a measurement:** read `components_read(verb="session_cache")` (`boundaries`, per harness
  and model) and compare it with the elapsed time (`docs/standards/automation/context-discipline.md`
  §The prompt cache is a per-harness measurement). A cold relaunch applies to `budget:` (the invariant above), a host that exposes no channel (no
  `SendMessage` in your grants, or a handle that cannot be messaged), a lost `agentId`, a
  decision taken outside the measured window, and a decision that repeats one already in the
  epic's `## Design`: that repetition goes to the report with the two notes, `needs-human` and the
  decision it already carried. **A resume is not a launch:** it counts
  in `resumes:` of the round block and in no `launches`.
- **The round record is resumable.** Each round writes `<ephemeral area>/autopilot/<date>/rounds.md`
  (one block per round: number, start ref, epic, specs placed, `launches`, `resumes`, next step,
  `open|closed`) at the end of every step 1–7. A round that returns `continue` stays `open`.
- **The deadline binds launches.** With `--until`, a worker starts only if it can finish before the
  deadline; what is in flight at the deadline is reported `continue` with its state.

## Workflow

### 1. Health
Resolve `cq` per [align/tool-resolution.md](.agents/quenching/references/align/tool-resolution.md)
§Resolving the tool; branch on the exit code. Read the root harness for the gate command and the
ephemeral area, and `shared.guidance.autopilot` from `config_read(verb="show", effective=true)` when declared: the project's focus and cautions, a criterion for
steps 2–3 within the forced-decisions invariant. Check, on `<base>` (`git_read(verb="base")`): `git stash list` is empty, `git worktree list` holds only this
run's worktrees, and the gate is green. Anything red there → this round's first spec is fixing it
(`specs_write(verb="create")`, then steps 4–5 on it alone).

**A dirty checkout is decided here.** Read
`git status --short` and split what it shows. A path the round record's `dirty:` line already names
opened the round with it: it is the human's work, an upgrade or a fix in progress. A path
that appeared after the round opened is this run's, and the audit of the invariants handles
it. For the human's, this session decides as the delegated owner, and the invocation authorizes
both answers: when a new spec is permitted, the fix spec above absorbs it; otherwise every
worktree of the round is cut from `origin/<base>`, which carries none of the base's uncommitted
files, and the cut proceeds on that authorization with the base still dirty, reporting
the paths it left in it. With neither answer the round stops before its first launch: `STATE: blocked`,
the dirty paths named. The answer is written in the round record as `dirty: <n> path(s) — <fix
spec|cut from origin/<base>>` before anything launches, and step 4 copies it into the epic's
`## Design`.

Then run the preflight once, **with the reservation probe**: a multi-machine run depends on the
origin accepting `refs/quenching/claims/*`, and the probe proves it. It creates and
deletes one ref on the origin, so `git_read(verb="preflight")` publishes nothing (no `read` tool reaches a
push); the autopilot asks for it on the CLI, under the human's delegation for the run:

<!-- cli: flag -->
```bash
.agents/quenching/bin/cq git preflight --probe-claims --json
```

Write its
six checks (`store`, `types`, `push`, `ghAuth`, `ci`, `claims`) in the round block as `preflight:`. `store`,
`push` or `ghAuth` in `fail` → fixing it is this round's first spec, like a red gate. `claims` in
`fail` (or `skipped`, the probe not run) → the remote refuses the reservation refs, or nothing proved it accepts them: the round runs unreserved (execute reports its
exit 2 and builds), and the report says another machine could pick the same spec. `mergesAllowed:
false` (CI unavailable) → steps 4–5 plan no merges and no chain that depends on a merge, and the
report says why. `warnings` (on Azure DevOps, the integration branch whose PRs no build policy
validates, or whose policies could not be read) → each one goes verbatim into the round block and
the report, before the first merge. Read the
round record first: an `open` round whose start ref is still reachable from `origin/<base>` resumes at its
recorded next step and keeps its `launches`; any other record opens a new round. Record the
round's start ref: `git rev-parse origin/<base>`.
**Done when:** `origin/<base>` is green, and either the checkout is clean or the dirty base was decided —
a fix spec, or an authorized cut from `origin/<base>` — and recorded.

### 2. Queue
List the loose specs (open, in no epic) plus the open members of epics of earlier rounds (`Autopilot <date> — rodada <n>`), of the "decide with the human" epics and of every other open epic of the store, with `specs_read(verb="list", limit=200)` (all pages, no stage) and their stage, records and ready verdict in one `specs_read(verb="status", specs=[<id>, …])` per 20 ids, never one `status` per spec, and the store's
errors with `specs_read(verb="validate", by_code=true)` (open specs by default; `phase="all"` adds the archive, ~118k chars of warnings). Before any enters or is developed, a `quenching-spec-scout` per batch proves
it is still relevant against the current code and the `shared.guidance.autopilot` of step 1, and classifies it
`relevant`, `superseded` (another spec or merge already absorbed the pain: cite it), `stale` (a cited `path:line` or command no longer exists) or `needs-human`:

- `superseded` or `stale` → record the evidence in `## Outcome`
  (`specs_write(verb="section_write", spec=<id>, heading="Outcome", body=<body>)`) and `specs_write(verb="promote", spec=<id>, outcome="abandoned")`; a round epic left with no open member is closed;
- it needs the human (the forced-decisions list) → into the human composite, all in one `specs_write(verb="link_add", epic=<human-composite>, members=[{"spec": <id>}, …])`;
- its `claim` is `live` and not `mine`, or a `step` of `specs_read(verb="waiting")` names it or its
  composite and no `claim` of it is `live` and `mine` (that build goes on) → it stays out of this
  round's queue, named in the report with the holder (`take` is the human's) or the step's owner; an
  expired or terminal lease leaves it in;
- otherwise it joins this round's queue.

**A scoped run** (a declared epic or `milestone:<id>` in `$ARGUMENTS`) queues only the `order` of
`specs_read(verb="next", epic=<id>|milestone=<id>, autonomous=true)`, in that order; its `leftOut`
rows go to the final report with their reason, and the map of step 3 is skipped.

**Open epics.** For each open epic, declared (`level: epic`) or not, `specs_read(verb="epic_progress", epic=<id>)` decides:

- `progress` `done` = `total` → close it: `## Outcome` listing the members, then `specs_write(verb="promote", spec=<epic>, outcome="done")`, or `outcome="abandoned"` when `total` is 0; a declared epic with no member is never closed;
- a "decide with the human" epic with an open member → stays open, its members are not queued;
- otherwise its open members join the queue **through the epic**: the epic keeps its waves and steps 4–5 reuse it as is.

**Done when:** every loose spec and every open member of an open epic (a scoped run: every `order` and `leftOut` row) is queued, abandoned with evidence, reported or in the human epic, and every complete epic with members is closed.

### 3. Map
When the queue has fewer than three specs, run the mapping of
`/quenching-specs improve` steps 1–3 — read-only `quenching-spec-scout` agents per area, evidence plus
consequence, no duplicate of an open spec, at most 15 candidates, every `high` re-checked — with
this session deciding the owner's questions as the delegated owner, except those on the
forced-decisions list, which go to the human epic. Focus areas from `$ARGUMENTS` narrow the areas.
The map is ephemeral, under `<ephemeral area>/autopilot/<date>/`.
**Done when:** the candidates kept are listed with evidence, or the map found none.

### 4. Composition
**An epic taken from the queue is reused as it stands**: its waves are declared; composition creates a composite for the loose members, and the reused epic receives the round's dated bullets in its `## Design` as below.
**Mechanical capture, by default.** When the queue and the kept candidates already decide the
members (title, `complexity`, dependencies), this session creates the composite and the members
itself: search all pages of `specs_read(verb="list", limit=200)` by title first
(a match is reused), then `specs_write(verb="create", name=<title>, complexity=<level>)` per member and
every member in one `specs_write(verb="link_add", epic=<composite>, members=[{"spec": <spec>, "group": <wave>, "after": [<label or member spec>]}, …])`
(one atomic write, refused whole; `after` may name a member spec of the same list, and the payload returns each `S<n>`), serializing any two members that touch the same files with `after:`.
Read an exit 2 before retrying.
**Decomposition, by this session.** Members not yet decided, or waves that need reading file
overlap, are decomposed here from the queue and the kept candidates (file overlap, not a token estimate),
then the composite and the members are created with the same `specs_write(verb="create")` and `specs_write(verb="link_add")`.
An epic this session creates (the composite, the human epic) is born whole: one
`specs_write(verb="create", name=<title>, complexity=<level>, sections=[{"heading": "Problem", …},
{"heading": "Design", …}])`, since an empty `## Problem` fails `validate` with `sp-empty-section`.
A reused epic's `## Design` is a read, an append and one write, because `section_write` replaces
the section: `specs_read(verb="section", spec=<epic>, headings="Design")`, the round's dated
bullets appended, the body back through `specs_write(verb="section_write", spec=<epic>,
heading="Design", body=<body>)`. Either way the `## Design` carries the **autonomy
policy** (the step 1 `shared.guidance.autopilot` verbatim, when declared; forced execution, push, PR and merge of every member after a verifier PASS, authorized by
this invocation, with its date) and **every decision this session took as the delegated owner**,
each a dated bullet with the evidence it rests on — the step 1 dirty-checkout answer, an abandoned
spec, a spec sent to the human epic, a proof not run — written before the launch that depends on
it, since a decision that lives in a brief is lost at the next relaunch; the briefs of steps 5 and 6
name the composite and the bullet. Check the result with
`specs_read(verb="epic_progress", epic=<composite>)` and `specs_read(verb="validate", by_code=true)`.
**Done when:** the composite exists with its waves, its `## Design` carries the dated policy and
this round's decisions, and `validate` raises no `sp-link-*` or `sp-empty-section` finding.

### 5. Orchestrate
A reused queue epic follows the same two modes below.
**Economy mode.** An epic with **at most 2 members, every one `low` or `medium`**, runs without
`quenching-spec-orchestrator`: this session launches `quenching-spec-runner` →
`quenching-spec-verifier` for each member and, after the PASS, publishes it itself (adopting the `pr` its `conclude` recorded; `/quenching-git pr-create autonomous` where that record is absent, then `git_external(verb="pr_merge")` on green CI, or on the green local gate where `shared.ci.enforce` relaxes it), with the acceptance rules
of the spec-orchestrator's protocol — steps 3 (delegation briefs), 4
(acceptance on a spec-verifier PASS, one `autonomous` runner spawn per member that develops, executes and concludes, the spec-verifier once before the publish, publish after the PASS,
one re-spawn) and 5 (retry, idempotency) of `agents/spec-orchestrator.md`.
A `GATE: ci` claim left `inconclusive` takes one more spec-verifier run at most, then `blocked` with `needs-human: nenhuma prova do gate`.
The order is verify once, sync at the merge: the verifier runs once on the head the runner
returned, and on a `merge-state` from `pr_merge` the runner goes back with `conclude` to merge the
base in (step 7), then the merge follows on green CI without a new verifier, unless the return
declares no clean merge. A PASS with `probes: not-run` is stamped `run.verifier=not-run`, never `pass`, and holds the merge until this session has run those probes under `agents/spec-verifier.md` §Behavior probes. From `pr_merge`, `queued`, `unknown` or `pending` with `message` `completion queued…` is not confirmed merged: call it again, up to 30 minutes in all, then report to the person. A `release-window` from `pr_merge` is a wait: the PR stays open, the member and its
dependents are reported as `waiting release-window: release <window.spec>`, and the run goes on with
the rest; it never abandons or closes the window.
Each prompt is ≤ 1,500 characters, and it OPENS with the fixed text every prompt of that type
shares — the word `autonomous`, the base, the model passed explicitly and the sentence "No git
stash, checkout or reset; work only in your worktree." — and CLOSES with the variables: the spec
id, the worktree, the epic id and the decision it carries. A fixed prefix lets two
prompts of the same type share a cacheable prefix; the gain between distinct agents is assumed (the table of `context-discipline.md` §The prompt cache is a
per-harness measurement covers generations inside one agent), and `components_read(verb="session_cache")` would confirm or refute it. Two members with a
dependency run in series; without one, in parallel (up to `maxWorkers` workers). Every launch counts
in `launches`, and the ceilings above bind it.
**Otherwise** (3 or more members, or any `high`/`xhigh`), start `quenching-spec-orchestrator` on
the epic with the word `autonomous`, the base branch and the deadline (≤ 1,500 characters), its
brief ordered the same way: the fixed sentence and the word `autonomous` first, the epic id, the
base branch, the deadline and the decision last, with `maxWorkers=<n>` (the ceiling above) beside the epic id.
Apply **Liveness** to every worker, in either mode. A spec returned `blocked` with a `needs-human:`
note takes the resume rule of the invariants: answered inside the measured window, it goes back to
the same agent by `SendMessage`; otherwise it moves to the human epic. `failed` or `continue` is
carried to the report with its note and waits for the next round; a `continue` whose note starts with `budget:` (the orchestrator's conductor
budget) is the exception, relaunched as the invariant above says.
**Done when:** every member is `done` or placed (economy mode), or the orchestrator returned its
fixed report and every non-`done` spec is placed.

### 6. Correctness review
After every epic that changed code, start `quenching-spec-reviewer` once (`model: opus`) over the epic's
merges (`git log --merges <round start>..origin/<base>`); the orchestrator does not launch it. It is
read-only, and the gate is the only thing it executes. It reports the findings it **reproduced** —
a command, its output, the `path:line` — and omits style, plus a security review of the same range when
the epic touched a grant, a hook or anything that executes. That review hunts the widening a worker
makes by mistake; deliberate evasion of the audit is outside it. The range gets one review.

Each finding the reviewer reproduced becomes a loose spec, its `## Problem` carrying the reproduction in the same
`specs_write(verb="create", sections=[…])`, queued for the next round; `NONE` creates none.
**Done when:** the review returned and each reproduced finding is a spec.

### 7. Gate and audit
On `<base>`: pull, run the gate, and the audit of step 1. Red → the first spec of the next round.
Then **release this round's reservations**: `specs_read(verb="claim_list")`, and for every row
with `mine: true` whose spec is a member of this round's epics, `specs_external(verb="claim_release", claim_id=<id>)`
(a worker that stopped without concluding leaves no lease to expire on its own). A lease of this
machine on a spec outside the round belongs to another session and stays; a `not-holder`
or exit 2 is printed in step 8.
Also audit orphan processes: list `pytest`, xdist (`exec(eval(sys.stdin.readline()))`) and `functional-checks.sh` processes whose working directory sits in a slot with no live worker, end them by PID with their children, and print each in step 8: a worker that returned leaves none running.
Then decide whether to stop:

- **deadline** — `--until` is reached, or no worker of a next round could finish before it;
- **dry queue** — a whole round in which the queue (step 2), the map (step 3) and the review
  (step 6) produced **no** spec with evidence and consequence.

Neither → without `--until-dry`/`--until`, close the round record (`closed`), print step 8 and
**stop: one round is the default**. With either flag, close the record and open the next round in a
**fresh context**: launch one sub-agent that follows this body from step 1 with the record as its
only input (counted as a launch). If a sub-agent cannot launch sub-agents, stop instead, with the
record `closed` and the next step printed as the invocation to resume in a new session
(`/quenching-specs autopilot --until-dry`).
**Done when:** the gate and the audit were read, and the run either stops or starts the next round
the flags asked for.

### 8. Final report
Print: in a scoped run, the `leftOut` rows with why; the launches used against `--max-launches` and the resumes it made; per epic, the merged
specs with their PRs; the human epic and its members; every decision
this session took as the delegated owner; specs in flight at the deadline, as `continue` with their
state; second stalls; and the tokens the run spent per model and agent type, read with
`components_read(verb="session_cost", transcript=<session id>)` one tier at a time; and the
conductor's own `cq` share, `cqShell` against `cqMcp` and the `fellToShell` verbs, read from
`components_read(verb="session_digest", transcript=<session id>)` (no id → skip both reads and say so). The report ends on `report-mold.md` §The residual sheet,
printed ready since no human is in the run: every stall, `continue`, `needs-human` NOTE, open PR and
owed cleanup is a `D<n>` with option A recommended and the exact next command, per
[questions.md](.agents/quenching/references/specs-develop/questions.md) §The residual sheet.
**Done when:** the report is printed.
