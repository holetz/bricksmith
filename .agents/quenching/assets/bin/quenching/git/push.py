"""`cq git push` — publish one local branch to one remote under its own name, with upstream.

`--lease <sha>` publishes a rewrite of the CHECKED-OUT branch (spec 2872): the full sha the remote
branch must still hold, sent as `--force-with-lease=<ref>:<sha>`. Never for the primary, the
integration or the store branch, and it does not sync the spec store.

The argv is fixed here: the branch must be a local ref and the remote a configured one, both
checked before git sees them, and the refspec is spelled out (`refs/heads/<b>:refs/heads/<b>`)
so neither can be read as an option or a force. Runs with `PUBLISH`: `audit.SAFE` without its
`core.hooksPath=/dev/null`, so the clone's own `pre-push` (the leak and identity gates) judges the
agent's push exactly as it judges a human's, and a hook that refuses is git refusing the push
(exit 1, nothing published). Reads keep the hooks off; publishing never does. The code branch is never
forced: never `--force`, never `--delete`, never a refspec the caller wrote. A pushed branch is a
sync point of the git spec store: the clone's pending store writes follow, reported under `specs`
and never undoing the code push. That sync rewrites only the store branch, as one parentless
commit under `--force-with-lease` against the tip it read (a fast-forward where the remote
refuses the rewrite). Where the specs or their cards live on Azure Boards, `boards_gate` reads
those Boards through `az` before git is asked to push, and refuses (`sp-az-unauthenticated`,
remedy `az login --allow-no-subscriptions`) instead of publishing a branch whose card cannot follow.
The one refusal that does not stop the code is `sp-az-destination-conflict`: which Boards hold the
cards is the repository's to declare, so the push lands, no card is touched and the refusal is
reported under `boards`.

Without `--lease` the code branch is never forced. The primary and the base branch take work only by PR,
as the `push` flow reads them, unless the repository declares `shared.git.protectBranches: false` or
the remote has no such branch yet.

Exit 0 pushed · 1 git refused the push (non-fast-forward, auth) · 2 refusal."""
from __future__ import annotations

import os
import re

from quenching.common.config import GitFlowRefusal, declared_flow, load_config
from quenching.common.git import _git_run
from quenching.common.output import FINDINGS, OK, emit, refuse
from quenching.common.remote import without_credentials
from quenching.git.audit import SAFE, _branch_ok, _commit, _run

_HOOKS_OFF = SAFE.index("core.hooksPath=/dev/null")
PUBLISH = SAFE[:_HOOKS_OFF - 1] + SAFE[_HOOKS_OFF + 1:]


def remote_probe(cwd: str, remote: str) -> bool | None:
    """Whether `remote` is configured: True (exit 0), False (exit 2, git's "no such remote" — a
    fact) or None (any other exit: git could not answer, which is neither yes nor no)."""
    if not remote or remote.startswith("-"):
        return False
    code = _run(cwd, "remote", "get-url", "--", remote)[0]
    return True if code == 0 else False if code == 2 else None


def remote_ok(cwd: str, remote: str) -> bool:
    return remote_probe(cwd, remote) is True


def boards_gate(cwd: str) -> dict:
    """`{}`, or the refusal that stops a publication before it happens: when this repository
    keeps its specs or their cards on Azure Boards, the identity must read those Boards now.

    Git authenticates through its credential manager and `az` through its own login, so the
    two fail apart: checked after the push, a missing `az login` leaves the branch published
    with no spec record and no PR. Any other repository pays nothing — not even an `az` call."""
    from quenching.common.config import find_repo_root
    from quenching.specs.config import load_config
    root = find_repo_root(cwd) or cwd
    try:
        cfg = load_config(root)
    except Exception:   # an unreadable config is refused by the store verbs, not here
        return {}
    from quenching.specs.cards import card_settings
    if cfg.get("backend") != "azure-boards" and card_settings(cfg, root)["provider"] != "azure-boards":
        return {}
    from quenching.specs.backends.azure import azure_boards_preflight
    return azure_boards_preflight(root)


def stops_publication(gate: dict) -> bool:
    """Whether the refusal of `boards_gate` holds the code back, or is only reported beside it."""
    from quenching.specs.backends.azure import AZ_DESTINATION_CONFLICT
    return bool(gate) and gate.get("code") != AZ_DESTINATION_CONFLICT


def boards_note(gate: dict) -> str:
    return f"; warning: the code was published, the cards were not: {gate['message']}" if gate else ""


FULL_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def long_lived(cwd: str, cfg: dict, remote: str) -> set[str]:
    """The base and the primary, as the flows read them. A declaration the flow refuses (an
    integration branch the remote lacks) still names its branches."""
    from quenching.git.base import _init_default_branch, _remote_head_branch, branch_flow
    try:
        flow = branch_flow(cwd, cfg, remote)
        return {flow["base"], flow["releaseBranch"]}
    except GitFlowRefusal:
        integration, release = declared_flow(cfg)
        primary = release or _remote_head_branch(cwd, remote) or _init_default_branch(cwd) or "main"
        return {primary, integration}


def protected_refusal(cwd: str, branch: str, remote: str) -> dict | None:
    cfg = load_config(cwd, detect_provider_info=False)
    shared = cfg.get("shared")
    declared = shared.get("git") if isinstance(shared, dict) else None
    if isinstance(declared, dict) and declared.get("protectBranches") is False:
        return None
    if branch not in long_lived(cwd, cfg, remote):
        return None
    if remote_ok(cwd, remote):
        code, out, _err = _git_run(cwd, "ls-remote", "--", remote, f"refs/heads/{branch}")
        if code == 0 and not out.strip():
            return None  # its first publication: there is no PR to open into a branch not there
    return {"code": "git-push-protected",
            "message": f"{branch} takes work only by PR: publish a work branch and open the PR with "
                       "`/quenching-git pr-create` (a release goes by `/quenching-git release`)"}


def lease_refusal(cwd: str, branch: str, remote: str, sha: str) -> dict | None:
    """Why a lease push of `branch` over `sha` is refused, else None. Git compares `sha` again at
    the push itself; this read only names the reason."""
    from quenching.git.base import branch_flow
    from quenching.specs.backends.git import STORE_BRANCH
    if not FULL_SHA.fullmatch(sha):
        return {"code": "git-push-lease-sha", "message": "--lease takes the full sha the remote "
                                                          "branch is expected to hold"}
    try:
        flow = branch_flow(cwd, load_config(cwd))
    except GitFlowRefusal as exc:
        return exc.err
    if branch in (flow["base"], flow["releaseBranch"], STORE_BRANCH):
        return {"code": "git-push-lease-protected",
                "message": f"{branch} is never rewritten: it receives work only by PR"}
    checked_out = _run(cwd, "symbolic-ref", "--short", "-q", "HEAD")[1].strip()
    if branch != checked_out:
        return {"code": "git-push-lease-branch",
                "message": f"--lease publishes only the checked-out branch ({checked_out or 'detached HEAD'}), "
                           f"not {branch}: run it from that branch's worktree"}
    code, out, err = _git_run(cwd, "ls-remote", remote, f"refs/heads/{branch}")
    if code != 0:
        return {"code": "git-push-remote-unreadable", "message": f"git could not read the branch: {err.strip()}"}
    held = next((line.split("\t")[0] for line in out.splitlines()
                 if line.endswith(f"\trefs/heads/{branch}")), None)
    if held != sha:
        return {"code": "git-push-lease-stale",
                "message": f"the remote {branch} is at {held or 'no commit'}, not {sha}: nothing was pushed"}
    return None


def cmd_push(args) -> int:
    cwd = os.getcwd()
    if args.branch.startswith("-") or not _branch_ok(cwd, args.branch):
        return refuse({"code": "git-push-ref-invalid",
                       "message": f"not a branch name: {args.branch}"}, args.json)
    sha = _commit(cwd, f"refs/heads/{args.branch}")
    if sha is None:
        return refuse({"code": "git-push-ref-invalid",
                       "message": f"no local branch named {args.branch}"}, args.json)
    if remote_probe(cwd, args.remote) is None:
        return refuse({"code": "git-push-remote-unreadable",
                       "message": f"git could not read the remote: {without_credentials(args.remote)}"}, args.json)
    if not remote_ok(cwd, args.remote):
        return refuse({"code": "git-push-remote-unknown",
                       "message": f"not a configured remote: {without_credentials(args.remote)}"}, args.json)
    lease = getattr(args, "lease", None)
    refused = (protected_refusal(cwd, args.branch, args.remote) if lease is None
               else lease_refusal(cwd, args.branch, args.remote, lease))
    if refused:
        return refuse(refused, args.json)
    gate = boards_gate(cwd)
    if stops_publication(gate):
        return refuse(gate, args.json)
    ref = f"refs/heads/{args.branch}"
    forced = [] if lease is None else [f"--force-with-lease={ref}:{lease}"]
    code, _out, err = _git_run(cwd, *PUBLISH, "push", "--set-upstream", "--porcelain",
                               "--no-follow-tags", *forced, "--", args.remote, f"{ref}:{ref}")
    if code != 0:
        emit(args.json, {"ok": False, "remote": args.remote, "branch": args.branch,
                         "message": err.strip()}, f"push refused: {err.strip()}")
        return FINDINGS
    if lease is not None:
        emit(args.json, {"ok": True, "remote": args.remote, "branch": args.branch, "sha": sha,
                         "replaced": lease},
             f"pushed {args.branch} ({sha[:12]}) to {args.remote} over {lease[:12]}")
        return OK
    from quenching.specs.commands.push import sync_store   # deferred: the store loads on success only
    from quenching.specs.config import find_repo_root
    specs = sync_store(find_repo_root(cwd))
    emit(args.json, {"ok": True, "remote": args.remote, "branch": args.branch, "sha": sha,
                     "specs": specs, **({"boards": gate} if gate else {})},
         f"pushed {args.branch} ({sha[:12]}) to {args.remote}" + _specs_note(specs)
         + boards_note(gate))
    return OK


def _specs_note(specs: dict) -> str:
    """The human tail a sync point adds: what the store sync sent, or why it did not."""
    if not specs.get("ok"):
        return f"; spec store not synced: {specs.get('message', '')}"
    note = (f"; spec store synced ({len(specs.get('sent', []))} spec(s) sent)"
            if specs.get("commit") else "")
    return note + "".join(f"; warning: {failure.get('message', '')}"
                          for failure in specs.get("cardFailures") or [])
