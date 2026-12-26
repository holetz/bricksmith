# quenching-guard

The guards `.claude/settings.json` hooks give Claude Code, for OpenCode. OpenCode does not run
those hooks, so this plugin applies the same rules **in process**, through the V2 plugin API
(`Plugin.define`, no subprocess).

| Rule | Where it comes from | How the plugin applies it |
| --- | --- | --- |
| a forced push (`--force`/`-f`, `--mirror`, a `+` refspec), `gh pr merge --admin` or `az repos pr update|create --bypass-policy true`, a PR to the release branch from a work branch (`gh pr create` or `gh pr new --base`, `az repos pr create --target-branch`), `gh pr edit --base` to it from any branch | `guard-shell.py` | `permission.hook("evaluate")` denies with the rule's message |
| `git push` (a dry run and help aside) and `git branch -d`/`-D`/`--delete`, also inside `sh -c`, `env`, `xargs` and their like | `guard-shell.py` | **denied** with the flow and the `cq` call. The Claude Code hook asks a person instead; here the event carries no permission mode, so an `ask` cannot be told apart from one `--auto` approves |
| a raw `gh pr merge` or `az repos pr update --status completed`/`--auto-complete true`, a branch or subject outside the declared patterns, a loop left in the background | `guard-shell.py` | the warning is held and delivered as an instruction entry |
| an agent's `Co-Authored-By:` or `Generated with` in a commit or PR message | `deny-claude-coauthor.py` | denied, with its opt-out (`QUENCHING_ALLOW_AGENT_COAUTHOR=1`) |
| `git worktree add` outside a `<repo>-slot-N` slot of the repository, or with `--detach`; a `.env*` copied or linked out of the checkout | `guard-shell.py` | the first is denied with `shared.git.worktreeGuard` and warned without it; the secret copy is only warned |
| `git switch` or `git checkout` that moves the primary checkout off its branch | `guard-shell.py` | denied with `shared.git.worktreeGuard`, silent without it |
| the native `worktree_create` tool (it has no permission step, so the permission hook never sees it) | — | `tool.hook("execute.before")` refuses it with `shared.git.worktreeGuard` (direct and Code Mode calls alike) and warns without it; no permission key refuses it (OpenCode v2.4.4), so without this plugin the worktree is detected and collected (spec 2308), never refused |
| a path of the generated surface | `guard-edits.py` | an `edit` permission is denied; the message names the source to edit |
| a write under `.specs/` with `backend: git`; `context: fork` or a `haiku` model introduced in the skill sources; a leak pattern introduced outside tests and fixtures | `guard-edits.py` | `tool.hook("execute.before")` reads the edit tool's `input` and throws with the same reason; the edited file is read for a path under the skill sources, for every replacement and for a whole-file write whose new text matches a leak pattern, so a secret formed by the junction of a replacement with its neighbours is refused as in `guard-edits.py` (about 0.5 ms per edit on a 138 kB file) |
| an edit in the primary checkout from a linked worktree session, or from a session whose `sessionID` holds a slot (named by the slot's lock on this host) | `guard-edits.py` + the `quenching-primary` marker, or the slot lock | in process, on each edit permission (no session permission rule is written), by real path, decided per `sessionID` (marker and locks read per session, cached for 5 s) |
| the spec the session is building | `spec-pointer.py` | `session.instructions.entry.put`, rewritten when the session compacts. The branch is that of the session's own directory (`session.get`); a child session (`parentID`), and one that cannot be read within half a second, gets none; off a spec branch the entry is removed |
| deploy and gate left pending | `pending.py` | an instruction entry that clears when the command runs. The test reminder exists only where the guard knows what clears it: the checkout declares `proof.cost.scopes`, or has `scripts/verify_repo.sh` or `scripts/toolchain`; any declared scope, `verify_repo.sh` or `scripts.toolchain.test` clears it |
| the shipped githooks not activated in this clone | `warn-hooks-inactive.py` | nothing: the plugin never sets `core.hooksPath` (the hooks run the open repository's launcher); only a `core.hooksPath` the clone declared activates them |
| the deployed surface of the worktree being of another version than the remote base's | `warn-surface-version.py` | nothing — a parity gap: `event` only observes in OpenCode and the plugin has no per-session warning channel beyond its instruction entries, so only `cq doctor` (the `surface:` line) reports it there |
| the per-user bootstrap not run (`cq` off `PATH`) or the deployed surface drifted from its manifest | `warn-deploy-health.py` | nothing — the same parity gap as the surface version: no per-session warning channel, so only the Python hook (Claude Code, Copilot) warns and the corpus skips its cases here |
| a shell with no timeout | — | `shell.hook("create.before")` caps `timeout` (10 minutes; the `maxTimeoutMs` option changes it) |

The values (patterns, branches, the agent list, the generated surface) are never copied here: the
plugin reads the `rules.json` that `cq deploy` writes beside the Python hook bodies, once, and again when its modification time changes. Absent or malformed, nothing is judged.

## Cost

A guard runs on every tool call, so the quiet path is free: a command with no `git`, `gh`, `nohup`,
`sleep`, `&` or `.env` is let through before it is tokenized, with no file read and no process; the rules and
the githooks answer are cached for a few seconds. `tests/cost.test.ts` and `tests/guard.test.ts` assert
that a quiet command touches nothing on disk.

## Conformance

`tests/corpus.test.ts` runs every case of `quenching/tests/fixtures/hooks/cases.json` — the same file
`quenching/tests/test_hook_conformance.py` runs through the Python bodies — so the two engines cannot
diverge. Two rules are left out: the warning that `HEAD` is already published before an amend or a
rebase, which needs a `git` process, and the ephemeral-write warning of `guard-edits.py`, which
judges the session's directory rather than the content.

## Install

`cq deploy` with the `opencode` harness copies the package into the target's
`.opencode/plugins/quenching-guard/` (manifest, README and `src/`), the folder OpenCode loads plugin
packages from on its own, so there is no path to write and no `plugins` entry in `opencode.json`.
The copy is rewritten on every deploy and listed in the deploy manifest, so `cq deploy --check`
reports a changed or removed copy; `cq doctor` reports the plugin absent only when no
configuration or plugin folder carries it. Restart the session after a deploy; removing the
harness (`cq deploy --remove`) is the uninstall. A manual install stays possible: add the package
directory to the `plugins` array of the OpenCode configuration.

```bash
cd integrations/opencode-guard
npm install
npm test        # the corpus and the cost checks, under vitest
npm run build   # tsc
```

## Limits

The plugin is not a security boundary: it reads the command text, so an alias or a variable goes
unseen. The permission hook is the denial path because the blocking contract of `tool.hook("execute.before")`
is not documented. The shape of a shell permission's `metadata` is read defensively (`command`, then the
resources; `cwd`, `workdir` or `directory`).
