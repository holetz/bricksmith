# Git conventions shared across the `git` pillar

The one home for what every command in the `git` pillar shares — the two layers a target may declare
to win before the plugin writes a text, which of them wins for which artifact, and the two
prohibitions that bind every git command. `isolation.md`, `commit.md`, `merge.md` and `pr.md` cite
this file.

## Contents

`components_read(verb="read", path=<this file>)` returns the heading index; `sections=["§X"]` addresses one.

## The declared-directive layer

<!-- rules -->

A target declares its directives for the texts this pillar writes in `.agents/quenching.json`
(or the legacy `.claude/quenching.json` while it exists), under `gitConventions` — one sub-key per
artifact:

```json
{
  "gitConventions": {
    "commitSubject": "Prefixe o subject com o ticket entre colchetes; imperativo, sem ponto final.",
    "branchName": "feat/<ticket>-<handle-kebab>.",
    "prTitle": "O subject do primeiro commit, sem o prefixo do ticket.",
    "prBody": "Tres blocos: o que muda, como provar, o que fica de fora.",
    "mergeSubject": "Merge <branch> (<strategy>)."
  }
}
```

Every value is **prose an agent follows**, as a `tagCatalog` value is; `<ticket>` above is the
target's own notation, not a field this pillar fills.

**Resolution is per artifact:**

| Order | What governs | When |
| --- | --- | --- |
| 1 | the caller's explicit value | `$ARGUMENTS` carries a subject, a title, a branch name |
| 2 | `gitConventions.<artifact>` | the sub-key is declared |
| 3 | `docs/standards/git/**` | §The read-if-present rule, for what the doc covers |
| 4 | the plugin's default | `commit.md` §Commit messages, `isolation.md` §Branch and worktree names |

**`shared.git.branchNaming: semantic` fills row 2** for the branch name, the commit subject, the PR
title and the merge subject the target wrote no directive for: `config` already carries them, so a
flow reads one place. The default, `plan`, fills nothing. `namingRefusedBy` names a declared hook
pattern that would refuse the convention: report it, never edit it.

Both declared layers arrive in **one** read, the call §The read-if-present rule runs:

```text
git_read(verb="conventions")
```

`config` carries the declared directives, `configUnknown` the sub-keys nothing reads; `governs`
and `declared` answer the docs layer and only it. **State in the report which layer governed each
artifact it wrote.**

`gitConventions` is read here and written by the target alone (§What is never done).

<!-- rationale -->

`gitConventions` outranks the target's own standard because it is addressed to this plugin by name
and is narrower — one artifact per sub-key — and a key that lost to `docs/standards/git/**` would be
dead in the repositories most likely to declare both. Sub-keys are per artifact because a target
routinely has a rule for commit subjects and none for merge subjects.

## The read-if-present rule

<!-- rules -->

Before the first commit of a run, look for the target's own conventions — **once**, and cheaply:

```bash
ls docs/standards/git/ 2>/dev/null
```

| What is found | What governs |
| --- | --- |
| one or more `docs/standards/git/**.md` | **the target's docs**, read and followed verbatim |
| nothing | the defaults below |
| a doc that covers only part (e.g. commit subjects but not merges) | the target's for what it covers, the defaults for the rest |

State in the report which one governed. This rule answers the docs layer only — a
`gitConventions.<artifact>` declared in `.agents/quenching.json` outranks it for that
artifact, per §The declared-directive layer's table.

**Never install a git standard into a target.** A human who wants their conventions written down
runs `/quenching-knowledge add`.

An `authority: background` git standard in the target still wins over these defaults.

An omitted commit subject uses the default grammar only when the caller resolves exactly one spec and
one actionable task; missing or ambiguous context refuses.

## What is never done, on any repo

<!-- rules -->

Three prohibitions, all about **whose** conventions win:

- **Never install `docs/standards/git/**` into a target** (§The read-if-present rule).
- **Never write `gitConventions` into a target's `.agents/quenching.json`** (§The declared-directive layer).
- **Never apply a convention the target did not declare and this file does not name**: a style
  inferred from `git log` is a guess.

Commit hygiene (`--no-verify`, `--no-gpg-sign`, amending, force-pushing, `git init` on the human's
behalf, `git add -A` over a task's declared files) is owned by
[specs-execute/execution.md](.agents/quenching/references/specs-execute/execution.md) §The commit and
§The precondition, and binds every command in this pillar.

<!-- rationale -->

A default written into the repo converts what this file *offers* into a rule the repo *declares*,
which then wins over this file forever. Reporting which layer governed tells the human whether their
convention was honoured.
