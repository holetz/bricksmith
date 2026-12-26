# Taking isolation, and recording it

How a checkout gets onto its own branch or worktree before code is written, and what gets recorded
once it has — the default form, the names, and the two records that survive it: the
`branch:` frontmatter record and the branch's own description line. Read
[conventions.md](.agents/quenching/references/git/conventions.md) first: the read-if-present
rule and the prohibitions bind here too.

## Contents

`components_read(verb="read", path=<this file>)` returns the heading index; `sections=["§X"]` addresses one.

## Isolation happens on the way into a build

<!-- rules -->

Isolation was a command of its own for one release, offered at any stage. It is now a **step inside**
`/quenching-specs execute`, taken once, before the first task is written.

**`cq` says whose checkout this is:** `git_read(verb="state", spec=<id>)` → `isolation.own` (no
`spec=` for work with none). It is never own on the base, the release branch or detached, nor when
a read failed. A linked worktree on a branch of no spec is own, one the person made by hand
included.

| `isolation.own` | What `execute` does |
| --- | --- |
| `true` | carries on here, stamping `branch:` with this branch when the record is missing |
| `false` | leaves this checkout as it stands and cuts a **worktree** from `origin/<base>`, unasked, over the work ref when it is alive |

**A recorded branch is never taken for gone.** `why: record-unseen` → `git fetch origin` once and ask
again. Still unseen → stop with `needs-human`, naming `isolation.work` and the command a person runs
to move the record: `.agents/quenching/bin/cq specs record <id> branch --supersede "<reason>" --set work=<branch>` <!-- cli: the person types it -->

A work ref checked out in another worktree is a **stop**: two checkouts building one spec fork it.

**A `hotfix/<id>-…` branch has the primary as its base** under the integration flow: it is cut from
`<remote>/<releaseBranch>`, and `branch.base` records the primary whether the branch is cut or
adopted. The record then carries the base through the gate, the PR, the merge and the reconcile. A
`hotfix/` branch that holds commits only the integration branch has was cut from the wrong base and
is refused, never adopted: cut it again from the primary.

**A plain branch is an override, never an offer.** It is taken when the human asks for it in the
run's own words — "no worktree", "use this checkout". A failed `git worktree add` is a **stop**,
never a fallback: a silent branch would leave the build in the main checkout.

`/quenching-specs create` and `/quenching-specs develop` take no branch: they write into `plans/` and
stay where they were run.

**Asking "am I isolated?" writes nothing and is answered elsewhere.** `specs_read(verb="next")`
reads the live ref and reports it, and demotes a spec whose branch is checked out somewhere else.
`/quenching-specs status` reads the frontmatter records and deliberately never asks git.

**Merging is not here.** It stays inside `/quenching-specs conclude`, behind its review and archive
gates.

<!-- rationale -->

**On `plan/<id>-<handle>` as the default name.** A branch named to it is greppable against
`specs_read(verb="list")`, and `git branch --list 'plan/*'` is the list of work cut by the default.

**On putting the worktree beside the repo.** Inside it lands in the tree the spec is about to change
and shows up in every `git status`, glob and checker; beside it, several specs build at once.

**The configuration has a neutral home.** The target's `.agents/quenching.json` (or the legacy
`.claude/quenching.json`) carries `worktreeSetup` beside the provider placement settings. Whether the
command resolves can only be judged against the new worktree's path, which `cq specs` is never told.

## Branch and worktree names

<!-- rules -->

```
plan/<id>-<handle>
```

The **default** when the isolation cuts the worktree; under `shared.git.branchNaming: semantic` it is
`<type>/<id>-<handle>` ([conventions.md](.agents/quenching/references/git/conventions.md) §The
declared-directive layer). The **ID leads and
is the whole identity** — `plan/974` resolves the spec on its own; the `<handle>`, kebab-case from
the title, rides along so `git branch` reads as names rather than as numbers and is never parsed
back. `specs_read(verb="next")` ranks on whether `plan/<id>-<handle>`, or a semantic
`<type>/<id>-<handle>` a target declares, is **alive**, so a branch named that way is what tells that ranking this spec is already under way without a stamped `branch`
record.

**The name is a default, never a contract.** A branch that is `isolation.own` is adopted as `work`
whatever it is named.

A worktree goes beside the repo, or in its `.worktrees/` folder when the machine asks for that, and it is a
**slot**:

```text
git_write(verb="worktree_acquire", branch="plan/<id>-<handle>", base=<base>, spec=<id>)
```

### Worktrees are slots

<!-- rules -->

A slot is a registered worktree named `<repo>-slot-<n>` that outlives its spec. `acquire` locks one
and switches it to the spec's branch; `specs_write(verb="reconcile", write=true)` releases it
after the merge — detached at the remote base and re-locked as free under `quenching: available`,
`.venv` and every regenerable cache kept. `git_read(verb="worktree_slots")` lists who holds each.

- **Two places, one rule.** A slot is `../<repo>-slot-<n>` or `<primary>/.worktrees/<repo>-slot-<n>`;
  cq and every guard recognise both without reading any configuration, and numbering and `max` count
  both. `shared.worktreeSlots.location` only says where a NEW slot goes: `sibling` (default) or
  `inside`. Under `inside`, `acquire` adds `/.worktrees/` to the common git dir's `info/exclude`
  before the first cut and cuts nothing when it cannot; the target's `.gitignore` is never touched.
- **Under `inside`, a repository that packages from its root excludes `/.worktrees/` in its own
  packager configuration and `.dockerignore`.** `info/exclude` is read by git and `rg`, not by a
  packer: a source distribution or a Docker build context would carry every slot. In hatch's sdist
  the `exclude` entry is `"/.worktrees/**"` (a bare `"/.worktrees"` still packs a slot's
  `.env.example`), and a `.gitignore` rule a target adds is anchored, `/.worktrees/`: unanchored, a
  build run inside a slot matches the slot's own path, hatch drops every `.gitignore` rule and packs
  the slot's `.env`.
- **`git clean` with `-f` twice at the root deletes `.worktrees/`**, held and locked slots included;
  the shell guard denies it there while slots sit inside. A single `-f` skips them.
- **Leaving the sibling place.** Under `inside`, `cq git worktree migrate` lists the free sibling
  slots it would remove and `cq git worktree migrate --write` removes them, the `min` floor aside:
  clean, HEAD reachable from a branch, remote-tracking branch or tag, no undeclared ignored file
  (empty directories do not count) and no process inside; each one kept is named with the reason.
  Where live processes cannot be checked (no readable `/proc`, as on macOS and Windows), every slot
  is kept. A held sibling stays and is removed when released. A removal git refuses leaves the slot
  clean and back in the pool under `quenching: available`, and `migrate --write` exits 1 naming
  git's reason (`failed` on its `kept` entry); a slot a rule keeps exits 0. Nothing is ever
  moved (`git worktree move` breaks a live session and a `.venv`'s absolute paths).
- **A free slot keeps its pool lock.** `git worktree remove`, which a client's own worktree cleanup
  runs without `-f -f`, refuses a locked tree, so the warm `.venv` survives a cleanup; `acquire`
  turns the pool lock into the holder's and a lost race falls through to the next slot. A
  machine-local `.code-workspace` projects the primary checkout and the active slots for the
  editor.

- With `--spec`, `acquire` reads the spec's `dependsOn` and refuses (exit 2,
  `git-worktree-open-dependencies`, each dependency listed with its phase) while any is not in
  `archive`: the worker would start on a base without what the dependency delivers. A human who
  accepts that passes `--allow-open-deps --reason <text>`; the payload's `openDependencies` carries
  the reason, `--allow-open-deps` without a reason is refused, and the orchestrator never passes
  it. Without `--spec`, or with no `dependsOn`, nothing changes. A branch a slot already holds is a
  build under way: `acquire` returns that slot, whatever the dependencies or steps say.
- With `--spec`, an open human step that holds the spec refuses the same way
  (`git-worktree-open-steps`, each step in `steps`), and the same two flags are the human's
  escape; the payload's `openSteps` carries the reason.
- **A live session keeps its slot.** At the ceiling a merged, clean slot is reused only when the
  session its lock names is not alive, the reading `release`, `stale` and `prune` use.
- `shared.worktreeSlots.max` (default 12) is a **ceiling**: at it, `acquire` refuses, or with
  `--wait` waits, and a timed-out wait is reported to the human. No worktree is cut past it.
- At the ceiling, `acquire` takes a held slot only when its branch has a commit of its own in its
  reflog (`commit`, `cherry-pick`, `revert`) and its tip is in the base, its tree is clean, it holds
  no ignored content `release` would refuse on, and no process has its cwd inside it. A branch that
  only fast-forwarded to the base is never taken. The taken slot's `.quenching/handoff/` is moved
  to the primary checkout, as `release` does.
- A reused slot, free or taken from a merged holder, gets its per-user bootstrap anew: the files
  `cq deploy` generated in `.quenching/bootstrap/` are removed (`bootstrapCleared` in the payload),
  since a previous branch's copy reads as drift to `cq deploy --check`, and after the switch they
  are written again from the running `cq`'s template (`bootstrapRegenerated`), and nothing else.
  A file git tracks in the slot is the branch's content: it is neither removed nor written, here or
  in a retirement, and all of them count as tracked when git cannot say. Nothing the branch declares is executed. Only when that generation fails does the payload carry `bootstrapWarning` (and the human
  output a `warning:` line): run `cq deploy --write` in the slot. No file cleared, nothing written.
- Nothing is written through a link. A bootstrap file, or a folder above it, that is a symlink is
  neither removed nor written (`bootstrapRegenerated` lists only what was written; `cq deploy` reports
  it as a conflict), a `.quenching/handoff/` reached through one is left where it is, and a shared path
  under a committed symlink is refused (`git-worktree-link-through-link`).
- `shared.worktreeSlots.min` (default 4) is a **floor**: `/quenching-git cleanup` never offers
  the lowest-numbered free slots up to it (`slot-floor`); free slots above it are candidates.
- A slot is released only clean: a dirty tree, or ignored content no `shared.regenerablePaths`
  entry covers, keeps it held — nothing of one spec leaks into the next, and nothing is committed or
  discarded to free it.
- A release names what it gives back: `spec` must be what the slot's lock names, and `branch` what
  the slot carries. A `spec` the lock does not name, or a slot that changed while the release ran, is
  refused `git-worktree-release-holder-changed`; the check and the detach run under the same pool
  mutex `acquire` claims under.
- With neither `spec` nor `branch`, a slot another live session holds is refused
  `git-worktree-release-held`, naming the holder. The caller's own session (`session`), a dead one, a
  lock naming no session and a lock quenching did not write are released as asked. A session ended
  when the process Claude Code lists for it is gone. It is dead by silence when OpenCode wrote
  nothing for it in an hour or, where neither answers, when its lock is older than an hour; its
  branch is then kept and reported (`branchKept`, with the commits no remote holds). `force`
  (`--force`) releases whoever holds the slot. Claude Code sub-agents share their parent's session
  id, so a flow always passes `spec` or `branch`.
- No message hands out a command that would free a live session's slot: a full pool gives
  `release` only for a holder that is dead or unrecorded, and `git_read(verb="stale")` preserves a live
  holder's slot (`holder-live`).
- Only slots count. A worktree under any other name — cut before slots, or by the harness — is
  listed and never counted, never taken; a merged one is removed with `retire`.

<!-- rationale -->

A fresh worktree costs a scan of every file an on-access antivirus sees — tens of thousands with a
venv — and a reinstall; a branch switch inside a warm slot rewrites only what differs.

### The worktree is the form

<!-- rules -->

`/quenching-specs execute` takes a **worktree**, unasked, whenever the build starts from the base.
The report states the **cost** — a fresh checkout carries only what git tracks, no installed
dependencies, no `.env`, no venv, no build output — and the `worktreeSetup` command that closes it
where the target declares one.

**A plain branch** is taken only on the human's explicit request: `git checkout -b` in the current
checkout, the same `branch:` record, no setup.

### A worktree the harness cut is adopted, never cut again

<!-- rules -->

The client may open the session already inside a worktree it cut — VS Code's **New Worktree** and
the Copilot CLI put it under `<repo>.worktrees/<branch with slashes as dashes>`, on a `copilot/*`
or `agents/*` branch. It is **not a slot**: `git_read(verb="worktree_slots")` lists it among the others,
never counts it, and `acquire` neither takes nor reuses it. Adoption is the whole handling:

- **A `SessionStart` hook runs `cq git worktree adopt` in the session's checkout.** The verb links
  the declared `sharedPaths`, symlinks each declared `shared.regenerablePaths` directory the
  primary holds and the worktree lacks — never overwriting a path already present — runs the
  declared `worktreeSetup` once per worktree (a marker in the worktree's own git dir), and reports
  the path, the branch and the inferred base.
- **The hook's message is a convenience; the side effects are the contract.** A client that
  discards SessionStart output still gets the tree prepared: the runner and the orchestrator call
  the verb themselves.
- **A worker given no worktree asks before cutting.** It works here when `isolation.own`, running
  `adopt` first; else it cuts. The orchestrator that stands in an adopted worktree holds one worker
  at a time and names that path in every prompt — one checkout cannot host two indexes, two HEADs
  or two branches.
- **Adoption takes no lock.** The harness opens one session per worktree and owns its lifecycle;
  the pool's own lock protects the slots, and the workspace projection lists an adopted worktree
  with `--all`.

### A target may declare a setup command

<!-- rules -->

`.agents/quenching.json`, at the repo root, under the `worktreeSetup` key:

```json
{"worktreeSetup": "./scripts/wt-setup.sh"}
```

The same file may declare repo-relative paths that must survive across checkouts, under
`sharedPaths`:

```json
{"sharedPaths": ["trabalho"]}
```

The isolation displays the declared list **verbatim** before it links anything. After
`git worktree add`, `git_write(verb="worktree_link")` materialises each path as a link to its sibling store
before the setup command runs. A setup script must not re-create, replace or remove a path declared
in `sharedPaths`; the link command owns that path for every checkout.

The sibling store sits beside the primary checkout: `<repo>.<path>`, the path's separators turned
into dots and its leading dots dropped (`.tmp` → `<repo>.tmp`, `a/b` → `<repo>.a.b`). A store left
under the older name with the dot kept (`<repo>..tmp`) is renamed to the new name by the next
`link` when the new one does not exist yet. A link pointing at the old name is then repointed. When
both exist, `link` refuses with `git-worktree-store-conflict` and moves nothing; the human merges
them.

See
[plugin-configuration.md](.agents/quenching/references/specs-align/plugin-configuration.md)
§The envelope and recognised namespaces.

Read by `specs_read(verb="config")` (exit 0 whether or not anything is declared) and run **once** by
`git_write(verb="worktree_add")`, immediately after the worktree is cut and linked, with **cwd inside the
new worktree** — the tree lacking the dependencies is the tree that must install them. The verb
reads the declaration from the worktree it just cut, the fetched base, never from the caller's
tree, so an uncommitted edit cannot choose what runs; `--no-setup` skips it. A raw
`git worktree add` (a second worktree inside a build) runs it by hand, the same way.
`.agents/quenching/bin/cq specs` reads the value and never executes it.

No file, no key, or a command that does not resolve all mean **no setup**, and none is a finding.
`specs_read(verb="doctor")` reports the two ways it can be *wrong*, both `warn`:
`sp-config-unknown-key` and `sp-config-unparseable`.

**Its consent is the declaration, displayed verbatim before it runs.** The command sits in the
target's tracked configuration and the block that reports the cut displays it verbatim: running it is
the default, under `autonomous` too, with no second prompt. A failing setup is reported and **never
undoes the worktree**.

## Recording the isolation

<!-- rules -->

```text
specs_write(verb="record", spec=<id>, name="branch", fields={"base": "main", "work": "plan/<id>-<handle>"})
```

`base` is whatever was checked out when the branch was cut. It is **not** assumed to be `main`.
`work` is derivable from `git branch --show-current` while the branch is checked out; `base` is
not — **after the merge, git cannot say what the branch was cut from**, which is the whole reason
the record exists and why it is captured while still true.

**Every resolved work ref gets `branch:` stamped**, including a branch this plugin never cut.
Older records read `work == base`: no isolation was taken, and an absent record means nobody decided
yet. The base is always alive, so a consumer ranking, diffing or merging reads `work != base`, never
the mere presence of the record — `specs_read(verb="next")` and `/quenching-specs conclude` do.

**For a branch this plugin cuts, `base` is an observed fact** — it was what stood checked out the
moment the branch was created. **For a branch it adopts, `base` is inferred**, in this order,
stopping at the first that answers:

1. the spec's own `branch.base` record, when one already exists;
2. the `base` that `git_read(verb="base")` resolves — the declared `shared.git.integrationBranch`,
   else `git symbolic-ref refs/remotes/origin/HEAD` (the default the remote declares), else
   `git config init.defaultBranch`, and then `main`. Its exit 2 (`git-flow-collision`,
   `git-flow-branch-missing`) stops the adopt with the payload's `remedy`.

**Show the inference on the same line as the confirmation, before stamping** —
`base: main — inferred; this branch was not cut by this command` — because the record is
write-once and that is the only moment disagreeing with it is cheap. Never derive `base` from
`git merge-base` or `--fork-point`: both answer a **commit**, not a branch name, and a commit
ancestral to three branches identifies none of them.

The record is `writeOnce: true`, and `specs_write(verb="record")` enforces it: a second stamp refuses (exit 2)
naming the value already held. A later run **reads** it rather than rewriting it, and a current
branch that disagrees with `work` is a finding to report.

**A rebuilt branch has one audited route, and only on an authorized rebuild** (the human's
decision, or the epic's recorded policy): `specs_write(verb="record", spec=<id>, name="branch",
fields={"work": "<rebuilt branch>"}, supersede="<reason>")`. It moves `work`, keeps the previous
head in `supersedes` and the reason in `reason`, and refuses on any other record, with no record
yet, or with the same head; `supersedes` and `reason` are never set by hand. The same write drops
the spec's `reviewed` record: the rebuilt branch carries a new diff the old head's review does not
cover, so the conclude reads it again and re-stamps.

**The record is not the signal.** A hand-cut `plan/<id>-<handle>` stamps nothing and a record outlives
its branch: "is this spec in flight?" asks git for a live ref, and the record only supplies the name
when it is not the default.

### Marking the branch with the specs it built

<!-- rules -->

Beside the `branch:` frontmatter record, `/quenching-specs execute` also marks the branch itself, in a
form that survives outside the spec's own file — a recognizable line in the branch's own
description:

```bash
git config branch.<name>.description
```

the same slot `git branch --edit-description` opens an editor on. After every task's commit, read
the current description and rewrite — never duplicate — the one line it owns:

```
quenching-specs: <id1>,<id2>
```

Other text in the description is preserved above and below it. A second spec built on the same
branch appends its ID to the same line. The read-merge-write, run by `/quenching-specs execute` after
every task's commit:

```text
git_write(verb="specs", branch=<work>, add=<id>)
```

**Never marked on the base.** The mark exists only when this command controls the branch it is
building on — one adopted or cut by the isolation. A legacy spec recorded with `work == base`
carries no mark, because the base is shared and was never this command's to describe.

`/quenching-specs conclude`, without a `--spec` argument, reads this same line to resolve which spec(s)
built the branch it is closing — the record git alone cannot reproduce once the branch is merged and
deleted.

<!-- rationale -->

The branch description ties to the ref, not a directory or a name a human might rename, and never
leaks into the branch's tree. It is local to the `.git` that wrote it and does not survive a clone or
fetch, which `/quenching-specs conclude`'s own fallback covers.
