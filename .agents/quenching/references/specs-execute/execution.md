# The execution contract — verify, review, commit

The owner of **how** `/quenching-specs execute` verifies and commits one task. The command body
owns the workflow (select → isolate → read → loop → hand off); this file owns the core mechanics,
while delegation and handoff cadence live in focused references.

**Where this contract stops.** It ends at the last task's commit; the branch review, the emergent `/docs/`, the merge and the archive belong to `/quenching-specs conclude`.

## Contents

`components_read(verb="read", path=<this file>)` returns the heading index; `sections=[…]` addresses one.

## The precondition: a clean tree

<!-- rules -->

**Refuse to start the loop while `git status --porcelain` is non-empty**, and say why: this command
commits one task at a time, and a commit cannot separate the task's diff from an unrelated edit
that was already sitting in the tree. The offer is to commit or stash first; the human may also
override and proceed, in which case the first commit will carry the pre-existing changes and the
report must say so.

**One dirty tree is the interrupted attempt of the next task.** When every
path `git status --porcelain` lists falls inside the `files:` of the next open task
(`specs_read(verb="next")`) plus what the deploy regenerates from them — the mirrors under
`.agents/`, `.claude/`, `.opencode/` and the deploy manifest, the set
[artifacts.md](.agents/quenching/references/specs-develop/artifacts.md) §Execution metadata already treats as implicit — the
diff is a run that died before its commit, and it belongs to that task. Adopt it as the task's
attempt (no WIP commit, no stash, no question): record
`specs_write(verb="discover", spec=<id>, text="decision: adopted interrupted attempt of <task>: <paths>")`,
then enter the loop for that task from its `verify:` (a red there is the attempt still unfinished,
not a pre-existing error) through the self-review and the commit. The baseline that needs a tree
with no code yet does not run over an adopted attempt; the report says so. A single path outside
that set keeps the refusal above.

**A clean tree whose interrupted attempt is already committed.** On a resume, the commits after the
last checked task's `commit:` whose subject names the next open task's id, every path inside that
same set, are that task's attempt set aside as a WIP commit. Adopt them (no amend, reset,
rebase or question): record `decision: adopted committed attempt of <task>: <shas>`, then run its
`verify:`. Green → check the task with `commit=` the newest of those shas and `subject=` its
subject verbatim; red → finish the task, commit the rest under the task's subject, and check on
that new sha. A commit with one path outside that set is not an attempt: stop and report it.

Not a git repo → no isolation and no commits; say that once and run the rest of the loop normally.

## The hook probe

<!-- rules -->

**Probe before writing any code:** a hook wired in `.claude/settings.json` whose script is gone fails every commit the loop makes. Ask once, in the same call as the tree and state reads:

```bash
python3 -c "
import json, pathlib, re
p = pathlib.Path('.claude/settings.json')
d = json.loads(p.read_text()) if p.exists() else {}
cmds = [h.get('command','') for g in d.get('hooks',{}).values() for e in g for h in e.get('hooks',[])]
gone = sorted({t for c in cmds for t in re.findall(r'[\w./\$\{\}-]+\.(?:py|sh|js|ts)', c)
               if not pathlib.Path(re.sub(r'\\\$\{?CLAUDE_PROJECT_DIR\}?/?', '', t)).exists()})
print('unresolved hook targets:', gone or 'none')"
```

Anything other than `none` → **report it before the first task**, name the hook and the missing
path, and let the human decide: fix the wiring, or build knowing every commit will trip it
(`--no-verify` is not the route). No `.claude/settings.json`, or nothing wired → silent.

## Isolation is taken inline, and only from the base

<!-- rules -->

The command body's step 2 takes the worktree and stamps `branch: {base, work}`, per
[git/isolation.md](.agents/quenching/references/git/isolation.md)
§Recording the isolation.

**The cut fires when `HEAD` is on the repository's base branch, and its form is a worktree.**
Anywhere else, the human already answered the question at checkout.

Two things the loop needs, whatever brought it there:

- **A spec whose `plan/<id>-<handle>` ref is alive but checked out somewhere else is already being built
  there.** A second run forks the work: say where it is and stop.
- **The loop commits on the work ref.** A failed worktree cut stops the run before the first
  task, and the report says the run did not start.

**Check before cutting.** A spec that is **already isolated** (its `plan/<id>-<handle>` ref
alive, or the `branch` record already stamped) has nothing left to take. Checking is `git branch --list "plan/<id>-<handle>"` plus the `branch`
record already inside the `status --json` the loop reads anyway.

## The verification policy

<!-- rules -->

Declared per spec in the frontmatter (`verification`), written by `/quenching-specs develop`, read by
`specs_read(verb="status", spec=<id>)`. The declared policy decides when to test.

| Policy | Run the `verify:` command |
| --- | --- |
| `per-task` | after every task |
| `per-section` *(default)* | after the last task of each `## N.` section |
| `end-of-plan` | once, after the final task |

A task with no `verify:` line falls back to the spec's own `## Validation` section, and failing
that, to whatever the repo's standards name as its check. **No verification available is a
finding to report**: say plainly that the task was implemented and not proved.

**A check that spawns billed agent sessions belongs in `## Validation`**, which `/quenching-specs conclude` runs **once**. When a task's `verify:` names one anyway, run the narrowest scope the tool offers and report the substitution.

**A harness that proves the *command surface* loads belongs to the command that edits the surface** — `/quenching-components command-new`, or `/quenching-components command-eval` for a description.

## The validation loop

<!-- rules -->

For each task the policy says to verify:

1. Run the task's `verify:` command, from its declared `cwd:` or, absent one, from the session's
   or worktree's root. **Run it without a pipe, and read the
   command's own exit**: a pipe returns the last stage's exit (`… | tail` exits 0 over a red suite).
   When a pipe is unavoidable, run under `set -o pipefail` and read the exit before shortening
   anything; `tail` and `head` read the output after the run that decides the tick.
2. **Passes** → the task is done; go to the diff self-review.
3. **Fails** → classify it first. Reproduce the failure in the base worktree (`.quenching/red`): it
   reproduces there → it is **pre-existing**, not this task's, and
   `/docs/standards/workflows/task-execution.md` §Pre-existing errors applies: a declared
   `[fix-preexistente]` task when the four criteria hold, else a spec captured with `specs_write(verb="create")`; the `verify:` keeps its scope. It does not reproduce → it is this task's own: read the failure, change
   the code, and run it again.

Two rules bound the loop:

- **Re-read from scratch after two consecutive failures.** Discard the working theory, re-read the
  task text, the files it declares, and the *current* diff (`git diff`) as if arriving fresh.
- **Stop when you stop making progress, and say so in the file.** There is no attempt counter.
  When the orchestrator judges that further attempts are repeating rather than converging, it
  writes the task blocked, with the reason:
  ```text
  specs_write(verb="task", spec=<id>, action="block", task=<id>, reason=<why, one line>)
  ```
  That writes a **visible marker into `## Tasks`** — `- [!] <id> <title> — blocked: <reason>` —
  and `specs_read(verb="next")` then skips it and offers the following task, so one bad task leaves the rest of the spec moving.

**`--block` requires `--reason`** (the tool refuses without one).

A regression test's RED is proved in a base worktree: §The RED proof.

A human resumes a blocked task by fixing the cause and un-blocking it —
`specs_write(verb="task", spec=<id>, action="uncheck", task=<id>)` returns it to `- [ ]` — after changing something.

## The RED proof — measured in a base worktree

<!-- rules -->

**A regression test's RED is measured in a base worktree.** Add a worktree
of the base (`git worktree add --detach .quenching/red <base>`; `--detach` because the primary holds
the base), copy the test in and run it there: the base lacks the fix, so the test fails with no patch
to apply. Record one evidence line:
`RED: <test> fails without <fix> (copied test, base worktree)`. A stash, checkout or reset would erase other agents' work.

**Run the copied test with `PYTHONDONTWRITEBYTECODE=1`** (and `-p no:cacheprovider` under pytest), so
no ignored cache blocks the removal. A Python test runs from `.quenching/red` on the base source with
the worktree's interpreter: `PYTHONPATH="$PWD/<src>" PYTHONDONTWRITEBYTECODE=1 "$WORKTREE/.venv/bin/python" -m pytest -p no:cacheprovider <test>`
(`<src>` the base's import root). Never `uv run` there (a fresh `.venv` without dev dependencies),
nor the venv alone (its editable install imports the fixed source: a false pass).
`PYTHONPATH="$PWD/<src>" "$WORKTREE/.venv/bin/python" -c 'import <module>; print(<module>.__file__)'`
must print a path under `.quenching/red`, or the proof is void.

**A JS package's copied test needs its installed dependencies** (`node_modules/` is ignored):
install them in the spec's worktree when absent (`npm --prefix <pkg> ci`), link them from its root
with an absolute target, `ln -s "$PWD/<pkg>/node_modules" .quenching/red/<pkg>/node_modules`, and run
`npm --prefix .quenching/red/<pkg> test`. **Delete the link before the removal** with
`rm .quenching/red/<pkg>/node_modules` (no `-r`, no trailing slash): `git worktree remove` refuses
the untracked link.

**Remove the RED worktree before returning**, at the fixed path you created and without `--force`: make the tree match the base again (delete the copied test if it is new; when it overwrote a file that already exists in the base, rewrite that file with `git -C .quenching/red cat-file --filters HEAD:<file> > .quenching/red/<file>`, which restores checkout bytes, including EOL and configured smudge conversions), run `git worktree remove .quenching/red`, then `rmdir .quenching` if empty. A leftover worktree or empty `.quenching/` under the spec's worktree keeps `retire` from retiring it.

## The diff self-review — four items, before every commit

<!-- rules -->

Over that task's diff only (`git diff`):

1. **Reuse** — does something in this repo already do this? A helper, a util, an existing pattern.
2. **Useless defense** — a try/except, a null guard, a fallback for a case that cannot occur here.
3. **Obvious comment** — a comment restating what the line plainly says. Delete it; keep the ones
   explaining *why*.
4. **Dead code** — anything added and not reached, left behind by an approach that changed
   mid-task.

Fix what it finds **before** committing.

## The commit — one per task

<!-- rules -->

After the self-review passes, **verify, stage the declared files, commit, assert the subject survived,
then tick the spec task with its subject and commit**. Every task with a diff gets its own commit
and stays resumable from it. The spec write is last: the specs store cannot
travel inside the local commit, and a failed write leaves the commit available for a retry.

**A diff that creates, moves, renames or deletes a module under `quenching/tests/fixtures/`, or
changes the declared proof layers or cost contract, runs the proof README check first (the
generated block lists those, not the test modules), `proof_write(verb="readme", check=true, root="<worktree>")`,
and a stale answer runs `proof_write(verb="readme", write=true, root="<worktree>")`
and stages `quenching/README.md` in this same task's commit (the README was not in the task's `files:`, so record it with one `specs_write(verb="discover")` line).**

Run the shell half as **one chained call** in the worktree, gate included; commit after it
exits 0, and tick after the commit:

```bash
cd <worktree> \
  && <the task's verify:> \
  && git add <the task's files>
```

```text
git_write(verb="commit", subject="<subject>", root="<worktree>")
specs_write(verb="task", spec=<spec-id>, action="check", task=<task-id>, subject="<subject the commit reported>", commit="<sha the commit reported>")
```

**The `&&` is the ordering:** verify before staging, staging before the commit, the
commit before the spec tick, and a broken link short-circuits every link after it. When the
spec's declared policy says this task is not a gate, the chain starts at `git add`.

Stage the task's declared `files:` by path, never `git add -A`. `git_write(verb="commit")` commits the existing index; the subject and sha it reports go to the spec write. A body the task requires (provenance, co-authors, an ADR reference) goes in a file passed as `body_file=<path>`; the verb keeps the subject check and a commit outside it is never the route.

If verification, staging or the commit **fails** (a rejecting hook, nothing staged), no spec
tick has happened: report the failure and leave the task unchecked. If the commit succeeds but the
spec tick **fails** (a network error, refusal or timeout), preserve the commit, report the
recoverable remote-write failure with its subject and sha, and retry the spec write on that commit.

The **subject line format** is the target repo's to declare. Read
[git/commit.md](.agents/quenching/references/git/commit.md)
§Commit messages: a repo with `docs/standards/git/**` owns the format outright and this contract defers to it; with nothing
declared, the plugin's default is `plan/<id>-<handle>: <task-id> <task title>`. A target's git standard is the target's own to write.

**Hard rules, each absolute:**

- **A failing hook is a finding to report**: the commit runs with `--no-verify` and `--no-gpg-sign` off.
- **A task passes when its test passes**: a test stays enabled, unskipped and present.
- **The `verify:` command, the test and the assertion stay as written.** Change the
  code, or report the task as blocked; editing the check is how a spec ships a lie with a green
  checkbox.
- **An earlier task's commit stays as committed**, and the branch is pushed without force.
- If the repo has no git, skip committing and say so once.

The chain's last link **asserts the subject survived**, and the rule is report rather than repair:
its `git log -1 --format=%s` must equal what was recorded.

The subject lands on the task line as `subject: <line>` with `commit: <sha>`; the sha is the stronger anchor. A `commit-msg` hook that only *adds* to the subject needs nothing; one that **replaces** it breaks the link: **report it as a finding and write nothing.**

With no git in the repo there is nothing to anchor to: tick the box without `--subject` and say so
once in the report.

**Declare before you commit: every path you change is declared in some task's `files:`**; the verifier fails any path outside the union, except the deploy's mirrors and manifest when a path under `quenching/` changed. Before the commit, run `git status --porcelain`; a path no task declares is added to the current task's `files:` (or a declaring task is appended) first.

**A task with no `files:`** (absent, `files: []` or `(operational)`) produces no diff, so there is no commit to anchor to. Its chain ends at the spec tick:

```text
<the task's verify:>, then, on exit 0: specs_write(verb="task", spec=<spec-id>, action="check", task=<task-id>)
```

The box ticks with no `subject`, no `git add` and no `git commit`. The spec-verifier excuses the missing sha only for `(operational)`: an absent line or `files: []` ticks the same way but owes a sha there, so a task that really writes nothing declares `(operational)`.
