# Wording a commit, and anchoring it to the task it closes

The default subject grammar this front writes, and how a task's commit resolves back to the task
line that recorded it. Read
[conventions.md](.agents/quenching/references/git/conventions.md) first: the read-if-present
rule governs whether the defaults below apply at all.

## Contents

`components_read(verb="read", path=<this file>)` returns the heading index; `sections=["§X"]` addresses one.

## Commit messages

<!-- rules -->

The default subject, one per task:

```
plan/<id>-<handle>: <task-id> <task title>
```

```
plan/session-tokens: 3.2 Add rate limiting to the auth middleware
```

Wrap the title rather than truncating it, and keep the subject under 72
characters where the title allows.

When the caller omits a subject during an incremental spec build, resolve the same grammar from
exactly one current spec and one actionable task. An explicit subject wins. No spec/task context,
no actionable task, or more than one candidate is a refusal.

The other subjects this front writes follow the same grammar:

```
plan/<id>-<handle>: merge (<strategy>)
plan/<id>-<handle>: record <what>
plan/<id>-<handle>: conclude <kind>: <what>
```

The `conclude` form is `/quenching-specs conclude`'s own commits (`conclude review`, `conclude
docs`, `conclude distil`, `conclude release`): the scope check reads the prefix to set them apart
from the tasks'. Under a semantic `commitSubject` (written, or filled by
`shared.git.branchNaming`) on a `<type>/<id>-…` branch it is
`<type>(<scope>): conclude <kind>: <what>`, read the same way.

An optional **merge-time squash** leaves the task subjects on the work branch; preserve that
branch when the archived records must continue resolving by subject.

## The subject is the anchor

<!-- rules -->

The task→commit link is the **subject line of the commit**, written onto the task line by
`specs_write(verb="task", action="check", subject=…)`:

```markdown
- [x] 3.2 Validate the token
      files: src/auth.py
      subject: plan/session-tokens: 3.2 Validate the token
```

It resolves by substring match:

```bash
git log --grep="<the recorded subject>" --fixed-strings
```

**The subject is known before the commit exists**, so the box is ticked with the commit, not after it.

- `/quenching-specs execute` ticks the box **first**, then commits the code and the ticked box together.
  Each task's own commit is the task's anchor.
- `/quenching-git merge` stamps `merge: {strategy, subject}` **after the merge is confirmed**, in the spec
  store: nothing is committed to the base branch, and a run that stops before the merge records none.

**Two forms are read, forever.** A spec built before this change carries `commit: <sha>` and
resolves by sha; neither form is backfilled.

The message carries no trailer and no machine-readable anchor. The commit path commits the existing
index only, with hooks enabled.

<!-- rationale -->

The recorded subject is whatever the target's own convention wrote (a ticket prefix, a sign-off); the
record follows and never imposes.

**On the default subject.** `git log --oneline` reads back as the spec's `## Tasks`; a subject grepped
by ID returns exactly that spec's commits; and the task id makes a `git revert` of one task
unambiguous.

**On `fast-forward` and `rebase` recording an explicit none.** The per-task commits land on the base
directly and their subjects resolve there, so a merge pointer would add nothing.

`merge:` is stamped after the merge and `## Outcome` says what the run **delivered**: an open PR
archived as `done` would assert something that has not happened.

### Where the subject can fail, and what is done about it

<!-- rules -->

A `commit-msg` hook that **replaces** the subject outright breaks the link. Substring matching
survives every hook that merely *adds* — a ticket prefix, a `Change-Id` trailer, a sign-off — which
is nearly all of them. After committing, `/quenching-specs execute` compares `git log -1 --format=%s` against
what it recorded and **reports a mismatch as a finding, writing nothing**: a correction made after
the commit would reintroduce the very ordering this design removed.
