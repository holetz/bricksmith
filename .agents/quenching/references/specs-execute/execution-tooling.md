# Specs execution — tooling rationale

The rationale behind the execution loop's tooling choices, loaded only when a command needs to explain one.

## Tooling asides, relocated

### Why `Bash` is unrestricted

<!-- rationale -->

`/quenching-specs execute` is the one specs command that runs the target repo's own toolchain — build, tests, linters, migrations, `git` — as part of implementing a task. Its siblings are scoped to `python3`/`py` because they only talk to `.agents/quenching/bin/cq specs`.

### Why the resolved-whole notice matters

<!-- rationale -->

When `cq` does not resolve, the body falls back to `Read`ing the cited file whole and says so in the report, because the run's context cost changes. Every rung above that fallback is the plugin's own file — the target-local `.agents/quenching/bin/cq` through the `bin/` shim on `PATH`, or the plugin path. A deployed target calls the manifest-owned `.agents/quenching/bin/cq`; there is no third rung ([align/tool-resolution.md](../align/tool-resolution.md) §Resolving the tool), and a copy under a target's `.claude/hooks/` is executed by nothing the plugin runs.

### Why the declared files, never their folder

<!-- rationale -->

On this repo the four subject folders a spec touched held 19 files (~31k tokens) against 5 files (~13k) for what `## Impact` declared, and that gap arrives at turn one, where every later turn re-sends it.

### Why there is no mechanical net for an undeclared contract

<!-- rationale -->

`specs_read(verb="validate")` warns when a declared standard has no task (`sp-impact-uncovered`); the inverse, a binding standard nobody declared, is not derivable, because deciding a standard governs a task is reading, not parsing, and every approximation re-reads the folder, the cost `/quenching-specs execute` step 4 removed.

### Why the spec's author declares the policy

<!-- rationale -->

Only the author knows whether this repo's suite takes four seconds or forty minutes:

- `per-task` — a fast suite, or a task set where each step can break the last.
- `per-section` — most repos; a section is the smallest independently shippable unit.
- `end-of-plan` — a slow suite, or an integration that is meaningless until the whole spec lands.

### Why the surface harness belongs to neither

<!-- rationale -->

Running it from the spec cycle charges every spec for a front most never touch.

### Why a marker and not a counter

<!-- rationale -->

An attempt count in a sidecar was machine state a human never saw: a task went quiet after five failures with no trace of why, and resuming bought five more attempts at the same wrong approach. A written reason stops unattended retry loops and stays legible to whoever unblocks it.

### Why re-read from scratch after two failures

<!-- rationale -->

Two failures in a row mean the third attempt repairs a mental model that was wrong at attempt one.

### Why the self-review is four items and not a code review

<!-- rationale -->

It runs per task, so a three-line change must not cost a full-diff read. Reuse is the most common cost of task-scoped work to skip; defensive code for an impossible state hides real failures.

### Why the spec task is recorded after the commit

<!-- rationale -->

The commit is a local fact; the task checkbox is a remote write that cannot travel inside it. Recording subject and sha after the commit lets a failed spec write be retried without rebuilding or amending the code commit. Chained in one call, the shell enforces verify before staging and the commit before the spec tick, and a broken link short-circuits the rest.

### Why each task has its own commit, and why both subject and sha

<!-- rationale -->

One task is one commit for the code and docs it named, plus one remote task record carrying the commit's subject and sha; no per-task bookkeeping commit exists. A bad task can then be blocked or undone without touching what landed, and review and reversion stay at task granularity. The subject is the durable human-readable anchor and survives a rebase; the sha is the direct machine anchor.

### Why discoveries are captured indiscriminately

<!-- rationale -->

Whether a finding is worth acting on is a later judgment, and asking the executor to make it mid-task is how a finding gets dropped for being inconvenient. Declared → write it. Emergent → record it in one line.

### Why delegation is priced, not just permitted

<!-- rationale -->

A sub-agent starts on a cold context and pays the full first read of every file it touches; where N tasks declare the same large file, that is N cold reads against the orchestrator's one warm one. The account is declared arithmetic over files on disk, not a measurement (`docs/standards/automation/session-evidence.md` §The rule a counted claim must obey): on `configurable-spec-backend`, 13 tasks declared the same ~37k-token file, so ~480k tokens task-by-task against ~150k for one orchestrator reading it once, and the delegation reads as a saving and is not one.

### This is not `context: fork`, and the never-fork rule is untouched

<!-- rationale -->

`context: fork` is forbidden on these commands because a forked context cannot present the mid-flow confirmations. Dispatching a `Task` for a bounded, file-scoped unit keeps the orchestrator in the live conversation, as `/quenching-knowledge glossary-backfill` and `/quenching-knowledge import` already do.

### Why the Handoff cadence is four events, not a judgment

<!-- rationale -->

Rewriting `## Handoff` after every committed task produced revisions ~90% identical on a 13-task run, and a judgment trigger ("when the underivable state changed") never fires in an unattended run. Each of the four events names an act the loop just performed, never an assessment.

### Why a section is the boundary, and why the size sets only the tone

<!-- rationale -->

The run's cost is `tokens × turns remaining`, so it grows with the square of the turn count: seven runs of ~45 turns cost roughly a seventh of one run of 300 for the same work (declared arithmetic, assuming resumption costs about nothing). A section is the smallest independently deliverable unit the front defines, and `per-section` is the default policy for the same reason, so a boundary is also where the suite has just run.

The recorded peak is read against the role budget of `docs/standards/automation/context-discipline.md` §Measured context budgets at a stage end, never at a section boundary: a boundary question cost more turns than the new session saved. For the worker the number is a size estimate and never stops the run; the conductor's budget is the one stop, checked between waves.
