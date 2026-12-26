# /quenching-git branch — step 1, load the rules and the state in one read

```text
components_read(verb="read", path=".agents/quenching/references/git/isolation.md", sections=["§Isolation happens on the way into a build", "§Branch and worktree names", "§Recording the isolation"])
components_read(verb="read", path=".agents/quenching/references/git/conventions.md", sections=["§The declared-directive layer", "§The read-if-present rule"])
git_read(verb="conventions")   # `config.branchName`, or absent
git_read(verb="state")   # `branch`, `isolation`, `status` (porcelain), `staged`, `remotes`
git_read(verb="base")
specs_read(verb="config", fields=["worktreeSetup", "sharedPaths"])   # or their empty values — exit 0 either way
```
`status` non-empty with `isolation.why: other-spec` → the dirt is that spec's: name it, and the
worktree cut proceeds. Otherwise, **an authorized cut is the one exception, and the authorization is the
caller's word, never this command's inference.** The autopilot's step 1 authorizes a worktree cut
from `origin/<base>` when the base is dirty and no fix spec may absorb it; a caller that says so in
its own words ("authorized cut", "cut from origin/<base> with the base dirty") proceeds. Name the
dirty paths first, say plainly that they stay in the base and never enter the new worktree, then
cut in step 3 from the remote tip, which carries none of them. The exception is **worktree-only**:
the Branch form runs `git checkout -b` in this checkout and would carry the dirt into the first
commit on the new ref, so a dirty tree there stays a refusal. Anything short of that explicit
authorization → refuse, name the offending paths, and stop; isolating a dirty tree carries whatever
was already sitting there into the first commit on the new ref, silently.
