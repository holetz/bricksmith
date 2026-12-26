# /quenching-git branch — step 4, take a slot, run the setup, and stamp

Take a slot; a failure is reported verbatim and nothing is stamped. **The branch starts from the
remote base**, because a PR merged through `gh` moves no local ref and the local `<base>` may miss
the dependency the run waited on:
```text
git_write(verb="worktree_acquire", branch=<branch>, base=<base>, spec=<id>, session=<session>)   # spec= whenever step 2 gave an ID, a recorded branch included
```
The MCP server does not inherit the session id: pass `session=` with `$OPENCODE_SESSION_ID` or `$CLAUDE_CODE_SESSION_ID` read from the shell, or the lock names `-` and the payload carries `sessionWarning` (the primary-checkout guard is inert for that slot).
`acquire` locks a free clean slot (`git worktree lock` is the mutex, its reason naming spec,
session, host and date), else cuts a new one while fewer than `shared.worktreeSlots.max` (12) exist,
else frees a held slot whose branch is already merged and whose session is not alive (the
reading `release` uses, so a session still finishing its spec keeps its slot, the caller's own
included); any other worktree is never counted and never taken. At the ceiling it refuses `git-worktree-slots-full` and names every holder, with a
`release` command only for one that is dead or unrecorded (a live session's slot is never freed
for it): rerun with `--wait` (it polls every `pollSeconds` up to
`waitMinutes`), and on `git-worktree-slots-timeout` (`needsHuman: true`) **stop and tell the human
the limit was reached** — never fall back to a one-off worktree or a branch. A fetch that fails
during the wait costs that lap only and a slot is never handed over on an older base; a wait that
ends with the fetch still failing exits `git-worktree-fetch-failed` (`needsHuman: true`,
`lastError`), not a full pool: quote `lastError` to the human, never a cause it does not name.
`git-worktree-base-missing` exits at once, waiting or not: the remote answered and has no such
base, so ask the human for the right one. The payload's `path`
is the worktree from here on. `add` (`--path <path>` instead of a slot) cuts a one-off worktree
only when the human asks for one by path.
With an ID from step 2, pass `--spec`: the verb refuses (exit 2, nothing cut) a spec that does not
exist or does not own `<branch>`, and after the cut stamps the `branch:` record itself, leaving one
that already names `<branch>` as it is
(`branchRecord` in the payload; a failed stamp is exit 1 and leaves the worktree). The verb fetches `origin <base>`, switches the slot to `<branch>` — an existing one, or one cut from
the fetched tip resolved to a commit — so
the branch has no upstream and a push without an explicit destination never targets the base —
and links the declared shared paths inside the slot. A fetch error is exit 2 and stops the
run; only a missing `origin` falls back to the local `<base>` (`fromRemote: false`, the
`NO-REMOTE` line), and the report says so. A link failure is exit 1 with `linkRefusal`: it does not
undo the worktree, and the verb does not run `worktreeSetup`. When the link succeeds, the verb
runs a declared `worktreeSetup` once with cwd inside the new worktree, printing the command
verbatim and its output on stderr (`setup` in the payload: `command`, `exit`, `ok`); a failing setup
is exit 1 and does not undo the worktree — report it apart from the cut. Do not run the setup a
second time; `--no-setup` skips it only when the human asks. **A worktree outside the project
directory is not the shell's cwd:** the harness may return the cwd to the base checkout after every
command, so from here on each command carries the worktree explicitly — `cd <worktree> && …` in
the same call, `git -C <worktree>`, `root=<worktree>` on a `quenching` tool — or a cwd-dependent tool (`cq` without
`--root`, `git diff`, tests) reads the base checkout and reports green over a tree that did not
change. On the CLI fallback `.agents/quenching/bin/cq git …` takes no `--root` on its write verbs
(a usage error) and runs as `cd <worktree> && .agents/quenching/bin/cq git …`. <!-- cli: fallback -->
A `quenching` MCP tool acts on the server's root, the session's directory, unless the call names
`root=<worktree>`: a verb that reads or writes the tree (`git_read(verb="state")`, `git_write(verb="commit")`) takes it on
every call. Then, only with an ID from step 2
(the Worktree form already stamped `branch:` through `--spec`; **Branch** form stamps it by hand):
```text
specs_write(verb="record", spec=<id>, name="branch", fields={"base": "<base>", "work": "<branch>"})   # Branch form only
git_write(verb="specs", branch=<branch>, add=<id>)
```
