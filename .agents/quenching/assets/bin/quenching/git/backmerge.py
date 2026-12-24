"""`cq git back-merge` — bring the primary back into the integration branch, by PR (spec 2699).

After any merge into the primary (a promote, a release, a hotfix) the integration branch must hold
it before the next spec is cut. The verb fetches `<remote>`, answers "nothing to do" when
`<remote>/<releaseBranch>` is already an ancestor of `<remote>/<integration>`, and otherwise opens
the PR primary → integration (or adopts the one already open), merges it through the same path as
`cq git pr merge` — whose base, the integration branch, is what makes
`shared.ci.integrationEnforce` apply — and proves the ancestry after a fresh fetch.

A merge that conflicts is never resolved here: the PR stays open and the payload carries
`reason: back-merge-conflict`, the `files` and the `recipe` (a branch cut from the primary, the
integration merged into it, a PR into the integration).

`--wait` bounds the whole merge: right after the PR opens the provider may report no check and an
unknown merge state for some seconds, so those answers are read again until the time is over.

Exit 0 contained already or merged · 1 the PR is open and `reason` says why · 2 refusal."""
from __future__ import annotations

import contextlib
import datetime
import io
import json
import os
import time
from types import SimpleNamespace

from quenching.common.config import GitFlowRefusal, azure_repository, load_config
from quenching.common.git import _git, _git_run
from quenching.common.output import (FINDINGS, OK, REFUSAL, emit, emit_err, flag_value,
                                     shell_line)
from quenching.git import pull
from quenching.git.pr import normalize_azure_pull_request

LISTED_COMMITS = 50
# What a provider answers while it still computes the PR it just opened.
TRANSIENT = ("no-checks", "gate-proof-required", "merge-state", "queued", "unknown")


def contained(repo: str, release: str, integration: str) -> bool:
    return _git_run(repo, "merge-base", "--is-ancestor", release, integration)[0] == 0


def conflicts(repo: str, release: str, integration: str) -> list[str] | None:
    """The files that conflict when `release` merges into `integration`; None when this git cannot
    merge without a checkout (`merge-tree --write-tree`, 2.38)."""
    code, out, _ = _git_run(repo, "merge-tree", "--write-tree", "--name-only", "--no-messages", "-z",
                            integration, release)
    if code == 0:
        return []
    return [p for p in out.split("\0")[1:] if p] if code == 1 and out else None


def recipe(remote: str, release: str, integration: str) -> list[str]:
    branch = f"back-merge/{datetime.date.today().isoformat()}"
    return [shell_line(["git", "fetch", remote, release, integration]),
            shell_line(["git", "switch", "--no-track", "-c", branch, f"{remote}/{release}"]),
            shell_line(["git", "merge", f"{remote}/{integration}"]),
            "resolve the listed files, git add them, git commit",
            shell_line(["cq", "git", "push", "--branch", branch, *flag_value("--remote", remote)]),
            shell_line(["cq", "git", "pr", "create", *flag_value("--base", integration),
                        "--head", branch]) + " --title <title> --body <body>"]


def _captured(action, **fields) -> dict:
    """The JSON one verb of `pull` prints, run in this process with its own argv shape."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        action(SimpleNamespace(json=True, spec=None, **fields))
    try:
        return json.loads(out.getvalue())
    except ValueError:
        return {"ok": False, "reason": "unreadable", "message": out.getvalue().strip()}


def open_pr(repo: str, release: str, integration: str) -> tuple[int, str] | None:
    """The open PR release → integration of this same repository; a fork's branch that carries the
    primary's name is another head, never adopted."""
    if pull._provider() == "azure-boards":
        code, out, _ = pull._az("repos", "pr", "list", "--status=active",
                                f"--source-branch={release}", f"--target-branch={integration}",
                                *azure_repository(repo), "--output=json")
    else:
        code, out, _ = pull._gh("pr", "list", f"--base={integration}", f"--head={release}",
                                "--state=open", "--json=number,url,isCrossRepository")
    try:
        rows = json.loads(out) if code == 0 else []
    except ValueError:
        rows = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get("isCrossRepository") or row.get("forkSource"):
            continue
        number, url = row.get("number"), row.get("url")
        if "pullRequestId" in row:
            seen = normalize_azure_pull_request(row)
            number, url = seen["id"], seen["webUrl"]
        if number and url:
            return int(number), url
    return None


def _create(repo: str, remote: str, release: str, integration: str) -> dict:
    span = f"{remote}/{integration}..{remote}/{release}"
    total = _git(repo, "rev-list", "--count", span).strip()
    listed = _git(repo, "log", f"--max-count={LISTED_COMMITS}", "--format=- %h %s", span).strip()
    body = (f"Brings `{release}` back into `{integration}`: {total} commit(s) the integration "
            f"branch does not hold yet.\n\n{listed}")
    if total.isdigit() and int(total) > LISTED_COMMITS:
        body += f"\n- … and {int(total) - LISTED_COMMITS} more"
    today = datetime.date.today().isoformat()
    return _captured(pull._create, base=integration, head=release, body=body,
                     title=f"Back-merge {release} → {integration} ({today})", work_item=None,
                     transition_work_items=False, delete_source_branch=False)


def _merge(url: str, wait: int) -> dict:
    """`pr merge`, asked again while the provider's answer is one of `TRANSIENT` and time is left."""
    deadline = time.monotonic() + wait
    while True:
        left = max(0, int(deadline - time.monotonic()))
        merged = _captured(pull._merge, url=url, wait=left)
        if (merged.get("ok") or merged.get("reason") not in TRANSIENT
                or time.monotonic() + pull.POLL_S > deadline):
            return merged
        time.sleep(pull.POLL_S)


def back_merge(repo: str, flow: dict, remote: str, wait: int) -> dict:
    """The payload; `code` in it is a refusal (exit 2), `ok: false` without one a finding."""
    integration, release = flow["base"], flow["releaseBranch"]
    fetch = ("fetch", "--quiet", remote, *(f"+refs/heads/{b}:refs/remotes/{remote}/{b}"
                                           for b in (release, integration)))
    code, _, err = _git_run(repo, *fetch)
    if code != 0:
        return {"code": "git-back-merge-fetch-failed", "exit": REFUSAL,
                "message": f"could not fetch {release} and {integration} from {remote}: {err.strip()}"}
    refs = f"{remote}/{release}", f"{remote}/{integration}"
    payload = {"ok": True, "head": release, "base": integration}
    if contained(repo, *refs):
        return {**payload, "action": "none"}
    files = conflicts(repo, *refs)
    found = open_pr(repo, release, integration)
    if found:
        number, url = found
    else:
        created = _create(repo, remote, release, integration)
        number, url = created.get("number"), created.get("url")
        if not url:
            return {**payload, "ok": False, "action": "none",
                    "reason": created.get("reason") or created.get("code") or "create-refused",
                    "message": created.get("message", "")}
    payload.update(action="open", number=number, url=url, adopted=bool(found))
    merged = {} if files else _merge(url, wait)
    if files or "mergeStateStatus DIRTY" in str(merged.get("message")):
        return {**payload, "ok": False, "reason": "back-merge-conflict", "files": files or [],
                "recipe": recipe(remote, release, integration),
                "message": f"{release} conflicts with {integration}; the PR stays open"}
    if not merged.get("ok"):
        return {**payload, "ok": False, "message": merged.get("message", ""),
                "reason": merged.get("reason") or merged.get("code") or "merge-refused"}
    payload["action"] = "merged"
    code, _, err = _git_run(repo, *fetch)
    if code != 0 or not contained(repo, *refs):
        return {**payload, "ok": False, "reason": "back-merge-unproven",
                "message": err.strip() or f"the PR merged, yet {refs[1]} does not hold {refs[0]}: "
                                          "read it again in a moment"}
    return payload


def cmd_back_merge(args) -> int:
    from quenching.git.base import branch_flow

    cwd = os.getcwd()
    repo = _git(cwd, "rev-parse", "--show-toplevel").strip()
    if not repo:
        return emit_err(args.json, {"code": "git-back-merge-no-repo", "exit": REFUSAL,
                                    "message": "not inside a git repository"})
    if not 0 <= args.wait <= pull.WAIT_MAX_S:
        return emit_err(args.json, {"code": "git-pr-wait-invalid", "exit": REFUSAL, "message":
                                    f"--wait must be between 0 and {pull.WAIT_MAX_S} seconds"})
    if args.remote not in _git(repo, "remote").split():
        return emit_err(args.json, {"code": "git-back-merge-remote-unknown", "exit": REFUSAL,
                                    "message": f"no remote named {args.remote!r}"})
    try:
        flow = branch_flow(repo, load_config(repo, detect_provider_info=False), remote=args.remote)
    except GitFlowRefusal as exc:
        return emit_err(args.json, exc.err)
    if flow["flow"] != "integration":
        return emit_err(args.json, {
            "code": "git-back-merge-trunk", "exit": REFUSAL,
            "message": "the trunk flow has no integration branch to bring the primary back to",
            "remedy": "declare shared.git.integrationBranch, or drop the back-merge"})
    payload = back_merge(repo, flow, args.remote, args.wait)
    if payload.get("exit") == REFUSAL:
        return emit_err(args.json, payload)
    head, base = payload["head"], payload["base"]
    human = {"none": f"{base} already holds {head}",
             "merged": f"merged {head} → {base}: {payload.get('url')}",
             "open": f"back-merge PR open: {payload.get('url')}"}[payload["action"]]
    if not payload["ok"]:
        human = "\n".join([f"back-merge pending: {payload['reason']} {payload['message']}".rstrip(),
                           *([f"PR: {payload['url']}"] if payload.get("url") else []),
                           *(f"conflict: {f}" for f in payload.get("files", ())),
                           *(f"  {step}" for step in payload.get("recipe", ()))])
    emit(args.json, payload, human)
    return OK if payload["ok"] else FINDINGS
