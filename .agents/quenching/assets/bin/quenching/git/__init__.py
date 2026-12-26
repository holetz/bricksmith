"""The `git` pillar's own entry point — deterministic subcommands over a repository's git
facts. No `doctor` and no `validate`: there is no artifact here for either to check, only
questions git (and, where declared, a host CLI) already has answers for — `## Design` of the
`pilar-git-e-specs-agnosticas-ao-git` spec says why the column stays 1x5 with this row
undoctored.

`base` is minted first (task 3.1). `specs`, `stale` and `conventions` (tasks 3.2-3.4) each add
one import and one `DISPATCH` row — the same shape `specs.commands.cli` and `knowledge.cli`
already use for their own pillars, kept flat here because five leaf subcommands need no
`commands/` package of their own."""
from __future__ import annotations

import argparse
import os
import sys

from quenching.common.config import GitFlowRefusal
from quenching.common.output import (REFUSAL, CliHelp, NoAbbrevParser, emit_err, fold_option,
                                     fold_positional)
from quenching.common.version import VERSION
from quenching.git.audit import cmd_audit
from quenching.git.backmerge import cmd_back_merge
from quenching.git.base import cmd_base
from quenching.git.builds import cmd_builds
from quenching.git.commit import cmd_commit
from quenching.git.conventions import cmd_conventions
from quenching.git.history import cmd_history
from quenching.git.hooks import cmd_hooks
from quenching.git.hotfix import cmd_hotfix_checks
from quenching.git.identity import cmd_identity
from quenching.git.inventory import cmd_inventory
from quenching.git.preflight import cmd_preflight
from quenching.git.promotion import cmd_promotion_branch
from quenching.git.prune import cmd_prune
from quenching.git.pull import cmd_pr
from quenching.git.push import cmd_push
from quenching.git.refresh import cmd_refresh
from quenching.git.release import add_parser as add_release_parser, cmd_release
from quenching.git.slugs import cmd_specs
from quenching.git.stale import cmd_stale
from quenching.git.state import cmd_state
from quenching.git.window import cmd_window
from quenching.git.workarea import cmd_workarea
from quenching.git.worktree import cmd_worktree

DISPATCH = {"base": cmd_base, "specs": cmd_specs, "stale": cmd_stale,
            "conventions": cmd_conventions, "worktree": cmd_worktree,
            "commit": cmd_commit, "audit": cmd_audit, "state": cmd_state,
            "push": cmd_push, "prune": cmd_prune, "pr": cmd_pr,
            "history": cmd_history, "preflight": cmd_preflight, "identity": cmd_identity,
            "hooks": cmd_hooks, "refresh": cmd_refresh, "workarea": cmd_workarea,
            "release": cmd_release, "inventory": cmd_inventory,
            "promotion-branch": cmd_promotion_branch, "window": cmd_window,
            "hotfix-checks": cmd_hotfix_checks, "back-merge": cmd_back_merge,
            "builds": cmd_builds}


READ_VERBS = ("base", "stale", "conventions", "state", "history", "preflight", "audit",
              "identity", "inventory", "hotfix-checks", "builds")


def build_parser() -> argparse.ArgumentParser:
    p = NoAbbrevParser(
        prog="cq git", description="a repository's git facts — deterministic, nothing to validate")
    p.add_argument("--version", action="store_true", help="print the version and exit")
    sub = p.add_subparsers(dest="cmd")

    sp = sub.add_parser("base", help="the base branch a spec merges into, and whether it is "
                                      "the host's own default")
    sp.add_argument("--json", action="store_true", help="machine-readable output")

    sp = sub.add_parser("inventory", help="the specs the integration branch carries and the "
                                           "primary does not yet: entry date and age, commits, "
                                           "paths, probable dependencies, unowned commits")
    sp.add_argument("--remote", default="origin", metavar="REMOTE",
                    help="default: origin")
    sp.add_argument("--doubts", action="store_true",
                    help="list only the commits in doubt, one trailer line each")
    sp.add_argument("--json", action="store_true", help="machine-readable output")

    sp = sub.add_parser("promotion-branch", help="cut a branch from <remote>/<release> and "
                                                  "cherry-pick -x the chosen specs' pending "
                                                  "commits in entry order (selective promotion); "
                                                  "never fetches or pushes")
    sp.add_argument("--specs", action="append", required=True, metavar="IDS",
                    help="inventory spec ids")
    sp.add_argument("--name", required=True, metavar="BRANCH", help="branch to cut")
    sp.add_argument("--remote", default="origin", metavar="REMOTE",
                    help="default: origin")
    sp.add_argument("--resume", action="store_true",
                    help="continue the branch")
    sp.add_argument("--json", action="store_true", help="machine-readable output")

    sp = sub.add_parser("back-merge", help="bring the primary back into the integration branch by "
                                            "PR: nothing to do when it already holds it; a "
                                            "conflict leaves the PR open with the files and the "
                                            "recipe")
    sp.add_argument("--remote", default="origin", metavar="REMOTE", help="default: origin")
    sp.add_argument("--wait", type=int, default=0, metavar="SECONDS",
                    help="wait for the checks (max 540)")
    sp.add_argument("--json", action="store_true", help="machine-readable output")

    sp = sub.add_parser("hotfix-checks", help="the `shared.git.hotfix.preflight` commands whose "
                                               "globs match this checkout's diff against the "
                                               "primary, listed and never run")
    sp.add_argument("--base", metavar="REF", help="default: origin/<releaseBranch>")
    sp.add_argument("--json", action="store_true", help="machine-readable output")

    sp = sub.add_parser("specs", help="read, add or remove native spec IDs in a branch's own "
                                       "`quenching-specs:` marking")
    sp.add_argument("branch")
    change = sp.add_mutually_exclusive_group()
    change.add_argument("--add", metavar="ID",
                        help="merge one native spec ID into the marking").spec_id = True
    change.add_argument("--remove", metavar="ID",
                        help="remove one native spec ID from the marking").spec_id = True
    sp.add_argument("--json", action="store_true", help="machine-readable output")

    sp = sub.add_parser("stale", help="branches merged or gone, and worktrees git still "
                                       "registers with no directory on disk — a report only")
    sp.add_argument("--remote", default="origin", metavar="REMOTE",
                    help="remote whose fetched branches are reported (default: origin)")
    sp.add_argument("--full", action="store_true",
                    help="also print the assessed worktrees, held slots, manifest and groups "
                         "(the default JSON: the result and their counts)")
    sp.add_argument("--json", action="store_true", help="machine-readable output")

    sp = sub.add_parser("builds", help="the build folders `shared.buildDirs` declares: list each "
                                        "one's children with sizes; remove only the listed "
                                        "paths named by --delete")
    sp.add_argument("--delete", action="append", metavar="PATH",
                    help="remove this listed path, after the human confirmed it; repeat for each")
    sp.add_argument("--json", action="store_true", help="machine-readable output")

    sp = sub.add_parser("conventions", help="read-if-present: whether the target declares "
                                             "its own docs/standards/git/**, or the "
                                             "plugin's defaults govern")
    sp.add_argument("--audit", action="store_true",
                    help=CliHelp("count, per author, the commits whose subject follows the "
                                 "declared `shared.git.subjectPatterns`"))
    sp.add_argument("--since", metavar="DATE",
                    help=CliHelp("audit only the commits from this date on (any date git "
                                 "accepts); default: the whole history of --ref"))
    sp.add_argument("--ref", metavar="REF",
                    help=CliHelp("the branch or ref the audit reads; default: HEAD"))
    sp.add_argument("--json", action="store_true", help="machine-readable output")

    sp = sub.add_parser("workarea", help="the work area's folder for one subject, created: "
                                          "specs/<id>/, handoffs/, improve/<date>/, "
                                          "etc/<YYYYMMDD_HHMMSS>_<slug>/ or another kebab-case "
                                          "subject, in the primary checkout's shared.workArea "
                                          "(the legacy .quenching/ when undeclared)")
    sp.add_argument("subject", nargs="?",
                    help="specs, handoffs, improve, etc or another kebab-case subject; "
                         "omitted, the root")
    sp.add_argument("--spec", metavar="ID", help="specs: the spec id")
    sp.add_argument("--slug", metavar="TEXT",
                    help="etc: the folder's short description")
    sp.add_argument("--root", metavar="PATH",
                    help="resolve this repository instead of the one the shell starts in")
    sp.add_argument("--json", action="store_true", help="machine-readable output")

    sp = sub.add_parser("worktree", help="take or give back a reusable worktree slot, adopt a "
                                          "linked worktree, materialise declared shared paths, or "
                                          "cut and retire a worktree")
    sp.add_argument("action", choices=("acquire", "release", "slots", "workspace", "migrate",
                                       "link", "adopt", "add", "retire"),
                    help="acquire: lock a free slot (or a new one under shared.worktreeSlots.max), "
                         "switch it to --branch, link and run `worktreeSetup`; release: detach a "
                         "clean slot at the remote base and re-lock it as free; slots: list "
                         "the slots and "
                         "who holds each; link: link each declared shared path; adopt: prepare a "
                         "linked worktree the quenching flow did not cut; add: fetch, cut, link "
                         "and run the declared `worktreeSetup` in a one-off worktree; retire: "
                         "remove a merged spec's worktree and `branch -d` its branch; "
                         "workspace: project the active slots into a machine-local "
                         "`.code-workspace`; migrate: under shared.worktreeSlots.location "
                         "inside, retire the free sibling slots (a dry run without --write)")
    sp.add_argument("--path", metavar="PATH", help="adopt: the checkout to prepare (default: the "
                                                    "current directory); add: the new worktree's "
                                                    "directory; retire/release: the worktree to "
                                                    "give back")
    sp.add_argument("--branch", metavar="BRANCH", help="acquire/add: the branch to switch to or "
                                                        "create; retire/release: the branch it holds")
    sp.add_argument("--base", metavar="BASE", help="acquire/add: the base branch to cut from; "
                                                    "retire/release: the base it must be merged into "
                                                    "(release: default the remote's HEAD)")
    sp.add_argument("--remote", default="origin", metavar="REMOTE",
                    help="acquire/release/add/retire: the remote whose base is fetched (default: origin); a remote "
                         "that does not exist falls back to the local base")
    sp.add_argument("--spec", metavar="ID",
                    help="acquire/add/release: the spec taking the worktree, or the one the slot "
                         "given back must hold. acquire/add stamp its `branch` record (acquire leaves one that already names --branch); refused before any write when the spec does not own --branch")
    sp.add_argument("--allow-open-deps", action="store_true", dest="allow_open_deps",
                    help="acquire: go on past an open `dependsOn`; needs --reason")
    sp.add_argument("--reason", metavar="TEXT",
                    help="acquire: why the open dependency is taken")
    sp.add_argument("--wait", action="store_true",
                    help="acquire: at the limit, retry every shared.worktreeSlots.pollSeconds "
                         "until a slot frees or it times out (then needs-human)")
    sp.add_argument("--timeout-minutes", type=int, dest="timeout_minutes", metavar="N",
                    help="acquire --wait: give up after N minutes (default "
                         "shared.worktreeSlots.waitMinutes, 30)")
    sp.add_argument("--session", metavar="ID",
                    help="acquire/release: the caller's session (default $OPENCODE_SESSION_ID "
                         "or $CLAUDE_CODE_SESSION_ID; MCP: pass it)")
    sp.add_argument("--force", action="store_true",
                    help="release: give the slot back whoever holds it")
    sp.add_argument("--no-setup", action="store_true",
                    help="acquire/adopt/add: skip the declared `worktreeSetup` (default: it runs "
                         "once, after the link)")
    sp.add_argument("--discard-ignored", action="store_true",
                    help="retire: remove the worktree despite ignored files that are not "
                         "symlinks")
    sp.add_argument("--write", action="store_true",
                    help="workspace: write the `.code-workspace` file (default: print it); "
                         "migrate: remove the slots it lists (default: a dry run)")
    sp.add_argument("--all", action="store_true",
                    help="workspace: include the free slots and every other registered worktree")
    sp.add_argument("--output", metavar="PATH",
                    help="workspace: the file to write (default: "
                         "<primary>/.vscode/quenching-slots.code-workspace)")
    sp.add_argument("--json", action="store_true", help="machine-readable output")

    sp = sub.add_parser("commit", help="commit with the given subject, staging only --path and "
                                        "ticking --spec/--task — never amends or skips hooks")
    sp.add_argument("--subject", required=True, metavar="SUBJECT",
                    help="the commit subject, resolved by the caller")
    sp.add_argument("--body-file", metavar="PATH",
                    help="a file holding the commit body, put after a blank line "
                         "(provenance, co-authors); the subject check stays")
    sp.add_argument("--path", action="append", dest="paths", metavar="PATH",
                    help="stage exactly this path first; repeat for each")
    sp.add_argument("--spec", metavar="ID",
                    help="the spec whose --task is ticked once the commit exists")
    sp.add_argument("--task", metavar="TASK", help="the task to tick; goes with --spec")
    sp.add_argument("--renew", action="store_true",
                    help="after the tick, renew the spec's reservation on the origin")
    sp.add_argument("--json", action="store_true", help="machine-readable output")

    sp = sub.add_parser("state", help="the checkout's branch, porcelain status, staged paths, stash "
                                       "entries and remotes — read with a fixed argv")
    sp.add_argument("--spec", metavar="ID", help="answer `isolation` for this spec").spec_id = True
    sp.add_argument("--json", action="store_true", help="machine-readable output")

    sp = sub.add_parser("history", help="read-only: a range's log, one commit's show, or a diff — "
                                         "a fixed argv with no output-to-file option")
    sp.add_argument("kind", choices=("log", "show", "diff"))
    sp.add_argument("revs", nargs="+", metavar="REV", help="log: a range or ref; show: one sha; "
                                                           "diff: one or two revisions")
    sp.add_argument("--path", action="append", default=[], metavar="PATH",
                    help="limit to this path; repeat for each")
    sp.add_argument("--max-count", type=int, default=50, metavar="N", help="log: commits shown")
    sp.add_argument("--name-only", action="store_true",
                    help="list the changed paths (payload `paths`); a revision git refuses answers "
                         "ok: false")
    sp.add_argument("--json", action="store_true", help="machine-readable output")

    sp = sub.add_parser("push", help="push one local branch to one remote under its own name, "
                                      "with upstream; forced only by --lease. The spec store syncs "
                                      "after a plain push")
    sp.add_argument("--branch", required=True, metavar="BRANCH", help="the local branch to push")
    sp.add_argument("--remote", default="origin", metavar="REMOTE",
                    help="a configured remote (default: origin)")
    sp.add_argument("--lease", metavar="SHA",
                    help="publish a rewrite of the checked-out branch over this full sha, which the "
                         "remote must still hold")
    sp.add_argument("--json", action="store_true", help="machine-readable output")

    sp = sub.add_parser("preflight", help="read-only by default: store writable, type catalog, push "
                                           "reach, gh auth and base CI availability — never skips a hook")
    sp.add_argument("--remote", default="origin", metavar="REMOTE",
                    help="the remote probed (default: origin)")
    sp.add_argument("--probe-claims", action="store_true",
                    help="also create and delete one refs/quenching/claims/* ref on the remote "
                         "(a write; off by default)")
    sp.add_argument("--json", action="store_true", help="machine-readable output")

    sp = sub.add_parser("prune", help="act on one item `cq git stale` reports — `branch -d`, "
                                       "`worktree remove`, a reported remote branch, or the "
                                       "release of a reclaimable slot")
    target = sp.add_mutually_exclusive_group(required=True)
    target.add_argument("--branch", metavar="BRANCH", help="a reported stale local branch")
    target.add_argument("--worktree", metavar="PATH", help="a reported orphan worktree")
    target.add_argument("--remote-branch", metavar="BRANCH",
                        help="a branch reported under remoteBranches for --remote")
    target.add_argument("--slot", metavar="PATH",
                        help="a held slot reported as a `kind: slot` candidate; released, "
                             "never removed")
    sp.add_argument("--remote", default="origin", metavar="REMOTE",
                    help="the remote the report reads (default: origin)")
    sp.add_argument("--expect-tip", metavar="SHA",
                    help="the tip the human approved; a moved tip is refused")
    sp.add_argument("--id", metavar="ID", help="the manifest id the human approved")
    sp.add_argument("--confirm-inactive", action="store_true",
                    help="the owner confirms the live worktree is inactive")
    sp.add_argument("--json", action="store_true", help="machine-readable output")

    sp = sub.add_parser("pr", help="the pull-request writes, with a fixed argv")
    pr = sp.add_subparsers(dest="action", required=True)
    pp = pr.add_parser("create", help="open a PR from --head into --base; prints its number "
                                      "and URL")
    pp.add_argument("--base", required=True, metavar="BRANCH", help="the branch it merges into")
    pp.add_argument("--head", required=True, metavar="BRANCH", help="the branch it publishes")
    pp.add_argument("--title", required=True, metavar="TITLE", help="the PR title")
    pp.add_argument("--body", default="", metavar="BODY", help="the PR body, sent on stdin; `-` reads it "
                                                     "from this command's stdin")
    pp.add_argument("--spec", metavar="ID", help="stamp this spec's `pr` record (number, url, "
                                                 "date) with what the PR just opened")
    pp.add_argument("--work-item", type=int, metavar="N",
                    help="Azure only: link this work item to the PR")
    pp.add_argument("--transition-work-items", action="store_true",
                    help="Azure only: transition the linked work items when the PR completes")
    pp.add_argument("--delete-source-branch", action="store_true",
                    help="Azure only: delete the source branch when the PR completes")
    pp.add_argument("--json", action="store_true", help="machine-readable output")
    pp = pr.add_parser("probe", help="read-only: is there an authenticated PR route for the "
                                     "configured provider?")
    pp.add_argument("--json", action="store_true", help="machine-readable output")
    pp = pr.add_parser("view", help="read-only: one PR's number, state, base and head as the "
                                    "configured provider reports them, with the head sha")
    pp.add_argument("--number", type=int, metavar="N", help="the PR's id")
    pp.add_argument("--url", metavar="URL", help="the PR's URL, instead of the number")
    pp.add_argument("--json", action="store_true", help="machine-readable output")
    pp = pr.add_parser("checks", help="read-only: a PR's checks as green|red|skipped|pending|none"
                                      "|error, their names, each one's result and, for none, why")
    pp.add_argument("--url", metavar="URL",
                    help="a GitHub pull URL or the Azure web URL `pr create` prints")
    pp.add_argument("--number", type=int, metavar="N",
                    help="the PR's id on the configured provider, instead of the URL")
    pp.add_argument("--json", action="store_true", help="machine-readable output")
    pp = pr.add_parser("record", help="stamp a spec's `pr` record with a PR opened elsewhere"
                                      "; checks --spec owns --head and the "
                                      "PR really publishes it")
    pp.add_argument("--spec", required=True, metavar="ID", help="the spec whose record is stamped")
    pp.add_argument("--head", required=True, metavar="BRANCH", help="the branch the PR publishes")
    pp.add_argument("--number", required=True, type=int, metavar="N", help="the PR's id")
    pp.add_argument("--url", required=True, metavar="URL", help="the PR's webUrl")
    pp.add_argument("--json", action="store_true", help="machine-readable output")
    pp = pr.add_parser("merge", help="merge on GitHub or Azure with a merge commit, on green CI unless "
                                       "`shared.ci.enforce` relaxes it (then the local gate proves)")
    pp.add_argument("--url", required=True, metavar="URL", help="the PR's URL")
    pp.add_argument("--wait", type=int, default=0, metavar="SECONDS",
                    help="re-read pending checks every 20s up to this long (max 540); "
                         "progress goes to stderr — keep it under the caller's Bash timeout")
    pp.add_argument("--spec", metavar="ID",
                    help="stamp this spec's `merge` record once the PR is merged")
    pp.add_argument("--allow-no-checks", action="store_true",
                    help="deprecated, no effect: declare `shared.ci.enforce` in the project "
                         "layer (required | when-present | off)")
    pp.add_argument("--gate-exit", type=int, metavar="N",
                    help="deprecated, no effect: a relaxed `shared.ci.enforce` reads the gate "
                         "record of the PR's head "
                         "(.quenching/gate/record.json), never a declared exit")
    pp.add_argument("--json", action="store_true", help="machine-readable output")

    add_release_parser(sub)

    sp = sub.add_parser("window", help="the release window: while a release is under test, a merge "
                                        "into the integration branch that touches it waits")
    window = sp.add_subparsers(dest="action", required=True)
    wp = window.add_parser("open", help="open the window for a release's specs; one at a time")
    wp.add_argument("--spec", required=True, metavar="ID", help="the release spec")
    wp.add_argument("--specs", action="append", required=True, metavar="IDS",
                    help="inventory spec ids")
    wp.add_argument("--json", action="store_true", help="machine-readable output")
    wp = window.add_parser("close", help="close the release's own window, or abandon any")
    wp.add_argument("--spec", metavar="ID", help="the release that opened it")
    wp.add_argument("--abandon", action="store_true", help="close any window; needs reason")
    wp.add_argument("--reason", metavar="TEXT", help="why it is abandoned")
    wp.add_argument("--json", action="store_true", help="machine-readable output")
    wp = window.add_parser("show", help="the open window and the commands the target declares")
    wp.add_argument("--json", action="store_true", help="machine-readable output")
    wp = window.add_parser("check", help="would the open window hold this PR? for a CI step or a "
                                         "branch policy: exit 0 free, 1 held or not judgeable")
    wp.add_argument("--base", required=True, metavar="BRANCH", help="the PR's target")
    wp.add_argument("--head", required=True, metavar="REF", help="the PR's commit")
    wp.add_argument("--source", default="", metavar="BRANCH", help="the PR's branch")
    wp.add_argument("--fork", action="store_true", help="the PR is a fork's")
    wp.add_argument("--json", action="store_true", help="machine-readable output")

    sp = sub.add_parser("refresh", help="fast-forward the local base branch to <remote>/<base> — "
                                         "never discards a commit or an uncommitted change, "
                                         "never switches a branch")
    sp.add_argument("--base", metavar="BRANCH", help="the base branch (default: the resolved base)")
    sp.add_argument("--remote", default="origin", metavar="REMOTE",
                    help="the remote read (default: origin)")
    sp.add_argument("--json", action="store_true", help="machine-readable output")

    sp = sub.add_parser("audit", help="the verifier's facts inside one registered worktree — "
                                       "status, stash, commits, scope, ancestry, reflog; "
                                       "runs no code of the audited branch")
    sp.add_argument("--worktree", required=True, metavar="PATH",
                    help="a worktree this repository registers")
    sp.add_argument("--base", required=True, metavar="REF", help="the base the branch merges into")
    sp.add_argument("--branch", metavar="BRANCH",
                    help="the spec's work branch (omitted or HEAD: the one the worktree has checked out)")
    sp.add_argument("--sha", action="append", default=[], metavar="SHA",
                    help="a sha the worker reported; repeat for each")
    sp.add_argument("--json", action="store_true", help="machine-readable output")

    sp = sub.add_parser("identity", help="read-only: refuse an author or committer email outside "
                                          "shared.gitIdentity.allowedEmails (the shipped hooks)")
    mode = sp.add_mutually_exclusive_group(required=True)
    mode.add_argument("--staged", action="store_true",
                      help="the identity the next commit will carry (pre-commit)")
    mode.add_argument("--pre-push", action="store_true",
                      help="every commit named on stdin by the pre-push hook")
    sp.add_argument("--remote", metavar="NAME",
                    help="--pre-push: the destination remote (the hook's first argument)")
    sp.add_argument("--json", action="store_true", help="machine-readable output")

    sp = sub.add_parser("hooks", help="point this clone's core.hooksPath at the shipped githooks "
                                       "(preview by default; never overwrites another hooksPath)")
    sp.add_argument("--write", action="store_true", help="write core.hooksPath (default: preview)")
    sp.add_argument("--json", action="store_true", help="machine-readable output")

    for verb in READ_VERBS:
        sub.choices[verb].add_argument(
            "--root", metavar="PATH",
            help="read this repository instead of the one the shell starts in; a relative "
                 "path in another option resolves against it")
    return p


def main(argv: list[str]) -> int:
    if "--version" in argv:
        print(f"cq git {VERSION}")
        return 0
    parser = build_parser()
    # `specs` takes the branch positionally; `--branch <b>` is folded into it, so both forms work.
    sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    verbs = {"specs": sub.choices["specs"]}
    argv = fold_option(argv, parser, verbs, "--branch")
    # The target of these verbs may come positionally; it becomes the option the parser declares.
    def pr_target(value: str) -> str:
        return "--number" if value.isdigit() else "--url"

    for path, flag_of in ((("pr", "view"), pr_target), (("pr", "checks"), pr_target),
                          (("pr", "merge"), lambda _: "--url"),
                          (("push",), lambda _: "--branch")):
        argv = fold_positional(argv, parser, path, flag_of)
    args = parser.parse_args(argv)
    if not args.cmd:
        parser.print_usage(sys.stderr)
        return REFUSAL
    root = getattr(args, "root", None)
    if root is not None:
        if not os.path.isdir(root):
            print(f"cq git: --root {root!r} is not a directory", file=sys.stderr)
            return REFUSAL
        try:
            held_cwd = os.getcwd()
        except OSError:
            held_cwd = None
        os.chdir(root)
    else:
        held_cwd = None
    try:
        return DISPATCH[args.cmd](args)
    except GitFlowRefusal as exc:
        return emit_err(getattr(args, "json", False), exc.err)
    finally:
        # An in-process caller keeps its cwd: `--root` moves it only for this call.
        if held_cwd is not None:
            try:
                os.chdir(held_cwd)
            except OSError:
                pass
