---
allowed-tools: Bash(cq:*), Bash(cq.cmd:*), Bash(git:*), Bash, Read, Grep, Glob, Agent, Task, TaskStop, SendMessage
---

# /quenching-specs autopilot — one round of improvement; more only on request

**Input**: `$ARGUMENTS` — no flag runs **ONE round** (steps 1–8) and stops. `--until-dry` repeats
rounds until the queue runs dry; `--until <date-time with offset>` (e.g. `2026-10-09T07:00-03:00`)
repeats them until the deadline (and still stops at a dry queue). `--max-launches <n>` sets the
launch ceiling; without it the ceiling is `shared.autonomy.maxLaunches` from `config_read(verb="show", effective=true)`
(default **40**, provisional: it is fixed only after the human reads the measurement of the last three runs), and the flag wins over the key. `--max-tree-tokens <n>` sets an opt-in ceiling on the tokens measured per
model across the tree, with **no default**: without it nothing is read or compared. Optionally focus areas as in `/quenching-specs improve`.
Typed by the human only: **the invocation is the human's delegation** for the whole run — every
forced execution, push, PR and merge below is authorized by it, and by nothing else.

This session is the **conductor**. It decides as the owner's delegate, keeps only summaries, and
never builds: reading, mapping, decomposing, building and reviewing are agents
(`quenching-spec-scout`, `quenching-spec-orchestrator` or, in economy mode, the spec-runner/spec-verifier pair with this session publishing, and the read-only opus
`quenching-spec-reviewer`, which this conductor launches at step 6). Decomposition is a step of develop, run in this session, never an agent. The spec-orchestrator's protocol (waves, workers, spec-verifier, acceptance, publication) lives in
`quenching/agents/spec-orchestrator.md`; do not restate it.

**Why `Bash` is unrestricted here.** Step 1 and step 7 run the gate the target's root harness
declares in its operating section (`AGENTS.md`; legacy `AGENTS.md`), whose command no fixed grant can name. No other
non-`cq`, non-`git` command is run.

## Invariants

- **Never forced.** A decision that **widens** a grant or a surface that executes code (hooks,
  scripts, CI, `allowed-tools`, an agent's `tools:`), or that chooses between designs of this
  autonomous protocol itself, is never taken by the conductor. It goes to the run's epic
  "decide with the human" — one per run, created on first need — and the round continues without
  it. **Narrowing** a grant is not widening it.
- **Relevance over activity.** A spec enters the run only with evidence (`path:line`, a command's
  output, a measurement) and a concrete consequence — the bar of `/quenching-specs improve`. "Nothing
  left to polish" is never a reason to invent work.
- **Findings become specs, never hot fixes.** What the correctness review finds is a spec of the
  next round; the conductor never patches `main` itself.
- **Liveness.** A worker with no activity for more than **20 min** (its transcript's mtime) and no
  live child process is stopped with `TaskStop` and relaunched **once**. `shared.autonomy.livenessMinutes` replaces the 20 minutes when set. A stall is a claim about
  the present: right before `TaskStop`, read the mtime and the child check **again**, stop only
  when the second reading still shows the stall, and write both readings (time, mtime, child
  present) in the round record beside the relaunch. A second stall goes to the
  final report, never a third launch.
- **Git is read-only for every agent this session briefs, except the orchestrator's workers.**
  Each brief forbids `git stash`, `checkout`, `switch`, `reset`, `restore`, `rebase`, `clean`,
  `commit --amend` and force-push. After every agent returns, audit `git status --short`,
  `git stash list` and `git worktree list`; any change is reported, never silently reverted.
- **Cost.** At most 3 workers at a time; each brief ≤ 1,500 characters, each return ≤ 800 words.
  Wait for completion notifications instead of polling. One correctness review per epic, never per
  spec. The conductor reads summaries, never diffs or file dumps.
- **The launch ceiling binds the whole tree.** Every `Agent`/`Task` launched in the run counts —
  children, grandchildren reported by returns, Liveness relaunches and follow-ups — in the
  `launches` field of the round record. Before each launch the conductor compares it with
  `--max-launches`; at the ceiling it admits nothing more, writes the record (`open`, next step)
  and reports `continue`. The count covers what the conductor and the returned reports show; what
  is in flight is declared `not measured`.
- **The tree-token ceiling is opt-in and per model.** Only with `--max-tree-tokens <n>`, before each
  launch the conductor reads `components_read(verb="session_cost")` (its default is the most recent session for this cwd, the conductor's own) and
  compares, per model, the measured tokens (`input + cacheRead + cacheWrite + output` of that
  model's `byModel` row) with `<n>`, never summing tiers. A model already at the ceiling, or with no
  margin (its measured total plus the largest measured total of a single agent of that model in the
  tree reaches `<n>`; with no agent measured, only the raw ceiling counts), admits nothing more: the
  conductor writes the record (`open`, next step) and reports `continue`. What is in flight or
  unmeasured is declared, never estimated.
- **A `budget:` continue is relaunched, not retried.** When the orchestrator returns `continue`
  with `NOTE: budget: …` — its own conductor budget, measured between waves, never a worker's size
  estimate — the conductor launches it again in a fresh context on the same epic. The
  relaunch counts in `launches` and is not a failure, but needs progress: at least one more spec
  `done` or `merged` than at the previous return. Without progress the epic goes to the report as
  `needs-human`.
- **A `needs-human:` already answered is RESUMED, not relaunched.** Keep the `agentId` every
  `Agent`/`Task` result returns. When an orchestrator (or, in economy mode, a `spec-runner`) returns
  `blocked` with `NOTE: needs-human: …` and the question is answered — by the human, or by this
  session as the delegated owner — write the answer as a dated bullet in the epic's `## Design`
  first (step 4's read, append, write), then hand it back to the SAME agent with
  `SendMessage({to: <agentId>})`, naming the epic and the bullet: the transcript is still warm, and
  a fresh launch pays to re-read spec, protocol and code for a question decided in minutes. **The
  window is not a constant:** read `components_read(verb="session_cache")` (`boundaries`, per harness
  and model) and compare it with the elapsed time; `docs/standards/automation/context-discipline.md`
  §The prompt cache is a per-harness measurement measures the documented five-minute subagent
  lifetime of the host as the case, and this body assumes no number of its own. A cold relaunch stays, and is
  never a resume, for `budget:` (the invariant above), for a host that exposes no channel (no
  `SendMessage` in your grants, or a handle that cannot be messaged), for an `agentId` lost, for a
  decision taken outside the measured window, and for a decision that repeats one already in the
  epic's `## Design` — that repetition goes to the report with the two notes, `needs-human` and the
  decision it already carried, never a second `SendMessage`. **A resume is not a launch:** it counts
  in `resumes:` of the round block and never in `launches`.
- **The round record is resumable.** Each round writes `<ephemeral area>/autopilot/<date>/rounds.md`
  (one block per round: number, start ref, epic, specs placed, `launches`, `resumes`, next step,
  `open|closed`) at the end of every step 1–7. A round that returns `continue` stays `open`.
- **The deadline binds launches.** With `--until`, no worker starts if it cannot finish before the
  deadline; what is in flight at the deadline is reported `continue` with its state.

## Workflow

### 1. Health
Resolve `cq` per [align/tool-resolution.md](.agents/quenching/references/align/tool-resolution.md)
§Resolving the tool; branch on the exit code. Read the root harness for the gate command and the
ephemeral area, and `shared.guidance.autopilot` from `config_read(verb="show", effective=true)` when declared: the project's focus and cautions, a criterion for
steps 2–3 that never widens a grant or authorizes what **never forced** forbids. Check, on `main`: `git stash list` is empty, `git worktree list` holds only this
run's worktrees, and the gate is green. Anything red there → this round's first spec is fixing it
(`specs_write(verb="create")`, then steps 4–5 on it alone).

**A dirty checkout is decided HERE, never discovered at the first worktree cut.** Read
`git status --short` and split what it shows. A path the round record's `dirty:` line already names
opened the round with it — it is the human's work, an upgrade or a fix in progress — while a path
that appeared after the round opened is this run's, and the audit of the invariants above handles
it. For the human's, this session decides as the delegated owner, and the invocation authorizes
both answers: when a new spec is permitted, the fix spec above absorbs it; when it is not, every
worktree of the round is cut from `origin/<base>`, which never carries the base's uncommitted
files, and the worktree cut proceeds on that authorization with the base still dirty, reporting
the paths it left in it. With neither answer the round stops before its first launch: `STATE: blocked`,
the dirty paths named. The answer is written in the round record as `dirty: <n> path(s) — <fix
spec|cut from origin/<base>>` before anything launches, and step 4 copies it into the epic's
`## Design`.

Then run the preflight once, **with the reservation probe**: a multi-machine run depends on the
origin accepting `refs/quenching/claims/*`, and only the probe proves it. The probe creates and
deletes one ref on the origin, so `git_read(verb="preflight")` never publishes it (no `read` tool reaches a
push); the autopilot asks for it on the CLI, under the human's delegation for the run:

<!-- cli: flag -->
```bash
.agents/quenching/bin/cq git preflight --probe-claims --json
```

The call is covered by the existing `Bash` grant; no new grant. Write its
six checks (`store`, `types`, `push`, `ghAuth`, `ci`, `claims`) in the round block as `preflight:`. `store`,
`push` or `ghAuth` in `fail` → fixing it is this round's first spec, like a red gate. `claims` in
`fail` (or `skipped`, the probe not run) → the remote refuses the reservation refs, or nothing proved it accepts them: the round runs unreserved (execute reports its
exit 2 and builds), and the report says another machine could pick the same spec. `mergesAllowed:
false` (CI unavailable) → steps 4–5 plan no merges and no chain that depends on a merge, and the
report says why. Hooks are never disabled and `--no-verify` is never passed. Read the
round record first: an `open` round whose start ref is still reachable from `main` resumes at its
recorded next step and keeps its `launches`; any other record opens a new round. Record the
round's start ref: `git rev-parse main`.
**Done when:** `main` is green, and either the checkout is clean or the dirty base was decided —
a fix spec, or an authorized cut from `origin/<base>` — and recorded.

### 2. Queue
List the loose specs — open, in no epic — plus the open members of epics of earlier rounds
(`Autopilot <date> — rodada <n>`) and of the "decide with the human" epics, with `specs_read(verb="list")`, and the store's
errors with `specs_read(verb="validate", by_code=true)` — never unfiltered: the whole store's warnings run to ~118k chars. Before any of them enters or is developed, one `quenching-spec-scout` per batch proves
it is still relevant against the current code and the `shared.guidance.autopilot` of step 1, and classifies it
`relevant`, `superseded` (another spec or merge already absorbed the pain: cite it), `stale` (a cited `path:line` or command no longer exists) or `needs-human`:

- `superseded` or `stale` → record the evidence in `## Outcome`
  (`specs_write(verb="section_write", spec=<id>, heading="Outcome", body=<body>)`) and `specs_write(verb="promote", spec=<id>, outcome="abandoned")`; a round epic left with no open member is closed;
- it needs the human (the **never forced** list) → `specs_write(verb="link_add", epic=<human-composite>, spec=<id>)`;
- its `claim` is `live` and not `mine` → another machine is building it: it stays out of this
  round's queue, named in the report with the holder, and is never taken (`take` is the human's);
  an expired or terminal lease does not keep it out;
- otherwise it joins this round's queue.

**Done when:** every loose spec and every open member of an earlier round is queued, abandoned with evidence, or in the human epic.

### 3. Map
Only when the queue is short (fewer than three specs): run the mapping of
`/quenching-specs improve` steps 1–3 — read-only `quenching-spec-scout` agents per area, evidence plus
consequence, no duplicate of an open spec, at most 15 candidates, every `high` re-checked — with
this session deciding the owner's questions as the delegated owner, except those on the
**never forced** list, which go to the human epic. Focus areas from `$ARGUMENTS` narrow the areas.
The map is ephemeral, under `<ephemeral area>/autopilot/<date>/`.
**Done when:** the candidates kept are listed with evidence, or the map found none.

### 4. Composition
**Mechanical capture, by default.** When the queue and the kept candidates already decide the
members (title, `complexity`, dependencies), this session creates the composite and the members
itself: search by title in `specs_read(verb="list")` first
(a match is reused), then `specs_write(verb="create", name=<title>, complexity=<level>)` per member and
`specs_write(verb="link_add", epic=<composite>, spec=<spec>, after=<labels>, group=<wave>)` (labels `S<n>` returned by
earlier `link add` calls), serializing any two members that touch the same files with `after:`.
Exit 2 is read, never repeated blindly. The model restrictions on code and classification stay as
they are.
**Decomposition, by this session.** Members not yet decided, or waves that need reading file
overlap, are decomposed here — never on a token estimate: propose the slices from the queue and the kept candidates,
then create the composite and the members with the same `specs_write(verb="create")` and `specs_write(verb="link_add")`.
Either way, write the composite's `## Design` — and write it as a READ, AN APPEND AND ONE WRITE,
because `specs_write(verb="section_write")` REPLACES the section: `specs_read(verb="section", spec=<composite>,
headings="Design")`, the round's dated bullets appended, the body back through
`specs_write(verb="section_write", spec=<composite>, heading="Design", body=<body>)`. It carries the **autonomy
policy** (the step 1 `shared.guidance.autopilot` verbatim, when declared; forced execution, push, PR and merge of every member after a verifier PASS, authorized by
this invocation, with its date) and **every decision this session took as the delegated owner**,
each a dated bullet with the evidence it rests on — the step 1 dirty-checkout answer, an abandoned
spec, a spec sent to the human epic, a proof not run — written BEFORE the launch that depends on
it. A decision that lives only in a brief is lost at the next relaunch; the briefs of steps 5 and 6
name the composite and the bullet instead of restating it. Check the result with
`specs_read(verb="epic_progress", epic=<composite>)` and `specs_read(verb="validate", by_code=true)`.
**Done when:** the composite exists with its waves, its `## Design` carries the dated policy and
this round's decisions, and `validate` raises no `sp-link-*` finding.

### 5. Orchestrate
**Economy mode.** An epic with **at most 2 members, every one `low` or `medium`**, runs without
`quenching-spec-orchestrator`: this session launches `quenching-spec-runner` →
`quenching-spec-verifier` for each member and, after the PASS, publishes it itself
(`/quenching-git pr-create autonomous`, then `git_external(verb="pr_merge")` on green CI, or on the green local gate where `shared.ci.enforce` relaxes it), with the acceptance rules
of the spec-orchestrator's protocol, cited and not restated — steps 3 (delegation briefs), 4
(acceptance only on a spec-verifier PASS, one `autonomous` runner spawn per member that develops, executes and concludes, the spec-verifier once before the publish, publish after the PASS,
one re-spawn) and 5 (retry, idempotency) of `quenching/agents/spec-orchestrator.md`.
The order is verify once, sync at the merge: the verifier runs once on the head the runner
returned, and on a `merge-state` from `pr_merge` the runner goes back with `conclude` to merge the
base in (step 7), then the merge follows on green CI without a new verifier, unless the return
declares no clean merge.
Each prompt is ≤ 1,500 characters, and it OPENS with the fixed text every prompt of that type
shares — the word `autonomous`, the base, the model passed explicitly and the sentence "No git
stash, checkout or reset; work only in your worktree." — and CLOSES with the variables: the spec
id, the worktree, the epic id and the decision it carries. Fixed prefix first is what lets two
prompts of the same type share a cacheable prefix; the gain BETWEEN distinct agents is ASSUMED, not
measured in this repository — the table of `context-discipline.md` §The prompt cache is a
per-harness measurement measures generations inside one agent — and `components_read(verb="session_cache")` is
the measurement that would confirm or refute it. Two members with a
dependency run in series; without one, in parallel (never more than 3 workers). Every launch counts
in `launches`, and the ceilings of the invariants above bind it. No new grant: this session already
holds `Agent` and `Task`.
**Otherwise** (3 or more members, or any `high`/`xhigh`), start `quenching-spec-orchestrator` on
the epic with the word `autonomous`, the base branch and the deadline (≤ 1,500 characters), its
brief ordered the same way: the fixed sentence and the word `autonomous` first, the epic id, the
base branch, the deadline and the decision last.
Apply **Liveness** to every worker, in either mode. A spec returned `blocked` with a `needs-human:`
note takes the resume rule of the invariants: answered inside the measured window, it goes back to
the same agent by `SendMessage`; otherwise it moves to the human epic. `failed` or `continue` is
carried to the report with its note, never
retried in this round; a `continue` whose note starts with `budget:` — the orchestrator's conductor
budget, never a runner's size estimate — is the exception, relaunched as the invariant above says.
**Done when:** every member is `done` or placed (economy mode), or the orchestrator returned its
fixed report and every non-`done` spec is placed.

### 6. Correctness review
After every epic that changed code, start `quenching-spec-reviewer` once (`model: opus`) over the epic's
merges (`git log --merges <round start>..main`); the orchestrator does not launch it. It is
read-only, and the gate is the only thing it executes. It reports only findings it **reproduced** —
a command, its output, the `path:line` — never style, and a security review of the same range when
the epic touched a grant, a hook or anything that executes. That review hunts the widening a worker
makes by mistake, never deliberate evasion of the audit (symlink, BOM, line separators, a diff
driver in `.git/config`): the audit is no sandbox. Never a second review of the same range.

Each finding the reviewer reproduced becomes a loose spec (`specs_write(verb="create")`, then its `## Problem` with
the reproduction), queued for the next round; `NONE` creates none.
**Done when:** the review returned and each reproduced finding is a spec.

### 7. Gate and audit
On `main`: pull, run the gate, and the audit of step 1. Red → the first spec of the next round.
Then **release this round's reservations**: `specs_read(verb="claim_list")`, and for every row
with `mine: true` whose spec is a member of this round's epics, `specs_external(verb="claim_release", claim_id=<id>)`
— a worker that stopped without concluding leaves no lease to expire on its own. A lease of this
machine on a spec outside the round belongs to another session and is left alone; a `not-holder`
or exit 2 is printed in step 8, never retried with `take`.
Also audit orphan processes: list `pytest`, xdist (`exec(eval(sys.stdin.readline()))`) and `functional-checks.sh` processes whose working directory sits in a slot with no live worker, end them by PID with their children, and print each in step 8 — a worker that returned must leave none running.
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
Print: the launches used against `--max-launches` and the resumes it made; per epic, the merged
specs with their PRs; the human epic and its members; every decision
this session took as the delegated owner; specs in flight at the deadline, as `continue` with their
state; second stalls; and the tokens the run spent per model and agent type, read with
`components_read(verb="session_cost")` and never summed across tiers; and the
conductor's own `cq` share, `cqShell` against `cqMcp` and the `fellToShell` verbs, read from
`components_read(verb="session_digest")`. The report ends on `report-mold.md` §The residual sheet,
printed ready since no human is in the run: every stall, `continue`, `needs-human` NOTE, open PR and
owed cleanup is a `D<n>` with option A recommended and the exact next command, per
[questions.md](.agents/quenching/references/specs-develop/questions.md) §The residual sheet.
**Done when:** the report is printed.
