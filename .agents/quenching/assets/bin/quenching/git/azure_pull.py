"""Azure PR completion behind the steward's fixed `cq git pr merge` grant.

An approved build validation policy certifies CI; approvals alone do not. The PATCH pins the
source commit and replaces completion options, so an old squash/bypass setting cannot leak in.
Unlike `az repos pr update`, it never re-reads and silently substitutes a newer source commit.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from urllib.parse import quote, unquote

from quenching.common.config import origin_remote
from quenching.common.output import FINDINGS, OK, emit, refuse
from quenching.common.remote import azure_target
from quenching.git.pull import POLL_S, _az, _foreign, _pr_key, _spec_vs_merge
from quenching.git.push import _specs_note
from quenching.specs.commands.push import sync_store
from quenching.specs.config import find_repo_root


AZURE_PR_URL = re.compile(
    r"https://(?:(?P<modern>dev\.azure\.com/[\w.-]+)|"
    r"(?P<legacy>[\w.-]+\.visualstudio\.com)(?:/DefaultCollection)?)/"
    r"(?P<project>[\w.%~-]+)/_git/(?P<repo>[\w.%~-]+)/pullrequest/(?P<number>[1-9]\d*)")
BUILD_POLICY = "0609b952-1397-4640-95ec-e00a01b2c241"
#: The Azure DevOps application id `az rest` asks a token for.
AZURE_DEVOPS_RESOURCE = "499b84ac-1321-427f-aa17-267ca6975798"


def _read(argv: list[str], kind: type):
    code, out, err = _az(*argv)
    try:
        data = json.loads(out) if code == 0 else None
    except json.JSONDecodeError:
        data = None
    if not isinstance(data, kind):
        return None, (err or out).strip() or "the provider returned no readable evidence"
    return data, ""


def _checks(number: int, org: str,
            results: list | None = None) -> tuple[str, list[str], str]:
    """The merge's verdict; `results`, when given, takes each counted policy's own result."""
    policies, message = _read(["repos", "pr", "policy", "list", f"--id={number}",
                               f"--org={org}", "--output=json"], list)
    if policies is None:
        return "checks-unreadable", [], message
    pending, failed, skipped = [], [], []
    certified = False
    ids: list = []          # the configuration id behind each of `results`
    for policy in policies:
        if not isinstance(policy, dict) or not isinstance(policy.get("configuration"), dict):
            return "checks-unreadable", [], "malformed policy evaluation"
        config = policy["configuration"]
        if config.get("isEnabled") is False:
            continue
        policy_type = config.get("type")
        if (not isinstance(policy_type, dict) or config.get("isEnabled") is not True
                or not isinstance(config.get("isBlocking"), bool)):
            return "checks-unreadable", [], "unreadable policy configuration"
        build = policy_type.get("id") == BUILD_POLICY
        if not build and config.get("isBlocking") is False:
            continue
        # A build policy's type says only `Build`: its own name tells one pipeline from another.
        settings = config.get("settings")
        own = settings.get("displayName") if build and isinstance(settings, dict) else None
        name = str(own or policy_type.get("displayName") or config.get("id") or "policy")
        status = policy.get("status")
        context = policy.get("context", {})
        if context is None:
            context = {}
        if not isinstance(context, dict):
            return "checks-unreadable", [], "malformed policy context"
        if results is not None:
            result = {"approved": "pass", "rejected": "fail", "queued": "pending",
                      "running": "pending", "notApplicable": "skipped"}.get(status, "unknown")
            if result == "pass" and build and context.get("isExpired") is True:
                result = "pending"
            results.append({"name": name, "result": result})
            ids.append(config.get("id"))
        if status == "approved" and build and context.get("isExpired") is True:
            pending.append(name)
        elif status == "approved":
            certified |= build
        elif status == "rejected":
            failed.append(name)
        elif status in {"queued", "running"}:
            pending.append(name)
        elif status == "notApplicable":
            if build and config.get("isBlocking") is not False:
                skipped.append(name)
        else:
            return "checks-unreadable", [name], f"unreadable policy status: {status}"
    if results is not None:     # one name on two policies says which is which
        names = [r["name"] for r in results]
        for row, ident in zip(results, ids):
            if names.count(row["name"]) > 1:
                row["policy"] = ident
    if failed:
        return "failed", sorted(failed), ""
    if skipped:
        return "skipped-required", sorted(skipped), ""
    if pending:
        return "pending", sorted(pending), ""
    return ("green" if certified else "no-checks"), [], ""


#: `_checks`' Azure states in the vocabulary `cq git pr checks` publishes for every provider.
CHECKS_STATE = {"green": "green", "failed": "red", "skipped-required": "skipped",
                "pending": "pending", "no-checks": "none", "checks-unreadable": "error"}


def checks_azure(args, match: re.Match) -> int:
    """Read-only `pr checks` for an Azure web URL: the build and blocking policies, by `az`."""
    org = "https://" + (match["modern"] or match["legacy"])
    results: list = []
    state, names, message = _checks(int(match["number"]), org, results)
    payload = {"ok": True, "url": args.url, "provider": "azure", "state": CHECKS_STATE[state],
               "checks": names, "results": results}
    if state == "no-checks":
        payload.update(reason="no-policy", message="no build policy evaluates this PR: the "
                                                   "target branch has no build validation")
    elif state == "checks-unreadable":
        payload.update(reason="unreadable", message=message)
    emit(args.json, payload, f"checks {payload['state']}: {' '.join(names)}"
         + (f" — {payload['message']}" if payload.get("message") else ""))
    return OK


def _repository(url: str, number: int, pr: dict) -> tuple[dict | None, str]:
    """`(refusal, "")` when `url` names a PR of a repository other than `origin`'s, or
    `(None, message)` when the provider cannot say which repository `origin` is."""
    target = azure_target(origin_remote(os.getcwd()))
    if target is None:
        return {"code": "git-pr-url-invalid",
                "message": f"not a pull request of this repository: {url} (origin names no "
                           "Azure DevOps repository)"}, ""
    org, project, repository = target
    own = (f"{org}/{quote(project, safe='')}/_git/{quote(repository, safe='')}"
           f"/pullrequest/{number}")
    if _pr_key(url) == _pr_key(own):
        return None, ""
    # A renamed repository or project keeps its id, which `origin`'s older names still reach.
    found, message = _read(["devops", "invoke", f"--org={org}", "--area=git",
                            "--resource=repositories", "--route-parameters",
                            f"project={project}", f"repositoryId={repository}",
                            "--api-version=7.1", "--http-method=GET", "--output=json"], dict)
    if found is None:
        return None, message
    named = pr.get("repository")
    if found.get("id") and isinstance(named, dict) and named.get("id") == found["id"]:
        return None, ""
    return _foreign(url, own), ""


def merge_azure(args, match: re.Match) -> int:
    number = int(match["number"])
    org = "https://" + (match["modern"] or match["legacy"])
    # URL segments remain encoded in the route; decode them once for az's URL builder.
    route = ["devops", "invoke", f"--org={org}", "--area=git", "--resource=pullRequests",
             "--route-parameters", f"project={unquote(match['project'])}",
             f"repositoryId={unquote(match['repo'])}", f"pullRequestId={number}",
             "--api-version=7.1", "--output=json"]
    payload = {"ok": False, "provider": "azure-boards", "url": args.url, "number": number}

    from quenching.git.window import merge_refusal, proven_note

    def finish(reason: str | None = None, message: str = "", **extra) -> int:
        payload.update(extra)
        if reason:
            payload.update(reason=reason)
            if message:
                payload["message"] = message
        else:
            payload["ok"] = True
            spec = getattr(args, "spec", None)
            if spec:
                from quenching.git.pull import _stamp_merge

                branch = str(pr["sourceRefName"]).removeprefix("refs/heads/")
                target = str(pr["targetRefName"]).removeprefix("refs/heads/")
                payload["merge"] = stamp = _stamp_merge(
                    spec, number, args.url,
                    subject=f"Merge pull request {number} from {branch} into {target}")
                if not stamp["ok"]:
                    payload.update(ok=False, reason="stamp-failed", message=stamp["message"])
                    emit(args.json, payload, f"merged {args.url}; `merge` record not stamped: "
                         f"{stamp['message']}")
                    return FINDINGS
            payload["specs"] = sync_store(find_repo_root(os.getcwd()))
        emit(args.json, payload, f"not merged: {reason} {message}".rstrip() if reason
             else f"merged {args.url} (noFastForward)" + proven_note(payload)
             + _specs_note(payload["specs"]))
        return FINDINGS if reason else OK

    def other_spec(data: dict) -> dict | None:
        """The GitHub route's refusal of another spec's PR, on what `data` reports."""
        spec = getattr(args, "spec", None)
        if not spec:
            return None
        head, base = (str(data.get(key) or "").removeprefix("refs/heads/")
                      for key in ("sourceRefName", "targetRefName"))
        return _spec_vs_merge(spec, number, base, head, bool(data.get("forkSource")))

    def already_merged(data: dict) -> int:
        bad = other_spec(data)
        return refuse(bad, args.json) if bad else finish(alreadyMerged=True)

    pr, message = _read(route + ["--http-method=GET"], dict)
    if pr is None:
        return finish("merge-state", message)
    if pr.get("pullRequestId") != number:
        return finish("merge-state", "the provider returned another pull request")
    foreign, unread = _repository(args.url, number, pr)
    if foreign:
        return refuse(foreign, args.json)
    if unread:
        return finish("unreadable", f"origin's repository unreadable: {unread}")
    if pr.get("status") == "completed":
        return already_merged(pr)
    source = pr.get("lastMergeSourceCommit") or {}
    head = source.get("commitId") if isinstance(source, dict) else None
    if not isinstance(head, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", head):
        return finish("merge-state", "source commit unreadable")
    if not all(isinstance(pr.get(key), str) and pr[key].startswith("refs/heads/")
               for key in ("sourceRefName", "targetRefName")):
        return finish("merge-state", "source or target branch unreadable")
    if bad := other_spec(pr):   # before the policies: another spec's PR spends no CI wait
        return refuse(bad, args.json)
    held = merge_refusal(os.getcwd(), pr["targetRefName"][len("refs/heads/"):],
                         pr["sourceRefName"][len("refs/heads/"):], head,
                         bool(pr.get("forkSource")))
    if held is not None:   # before the policies: a held PR spends no CI wait
        return finish(**held)
    deadline = time.monotonic() + args.wait
    while True:
        state, names, message = _checks(number, org)
        if state != "pending" or time.monotonic() + POLL_S > deadline:
            break
        print(f"checks pending; re-reading in {POLL_S}s", file=sys.stderr, flush=True)
        time.sleep(POLL_S)
    payload.update(checks=state, notGreen=names)
    from quenching.git.pull import ci_refusal

    refusal = ci_refusal(args, payload, {"no-checks": "none"}.get(state, state), head,
                         pr["targetRefName"][len("refs/heads/"):])
    if refusal is not None:
        return finish(refusal[0] or state, refusal[1] or message)
    now, message = _read(route + ["--http-method=GET"], dict)
    if now is None:
        return finish("merge-state", message)
    if now.get("pullRequestId") == number and now.get("status") == "completed":
        return already_merged(now)
    if (now.get("pullRequestId") != number or now.get("status") != "active"
            or now.get("isDraft") is not False or now.get("mergeStatus") != "succeeded"
            or now.get("sourceRefName") != pr.get("sourceRefName")
            or now.get("targetRefName") != pr.get("targetRefName")
            or now.get("lastMergeSourceCommit") != source):
        return finish("merge-state", "head, target, draft or merge status changed or is unclean")
    if bad := other_spec(now):   # again: the spec's records may have changed during the CI wait
        return refuse(bad, args.json)
    held = merge_refusal(os.getcwd(), now["targetRefName"][len("refs/heads/"):],
                         now["sourceRefName"][len("refs/heads/"):],
                         now["lastMergeSourceCommit"]["commitId"], bool(now.get("forkSource")),
                         payload)
    if held is not None:   # again: a window may have opened during the CI wait
        return finish(**held)
    body = {"status": "completed", "lastMergeSourceCommit": {"commitId": head},
            "completionOptions": {"mergeStrategy": "noFastForward", "squashMerge": False,
                                  "bypassPolicy": False, "deleteSourceBranch": False,
                                  "transitionWorkItems": False}}
    with tempfile.TemporaryDirectory(prefix="cq-pr-merge-") as scratch:
        path = Path(scratch) / "completion.json"
        path.write_text(json.dumps(body), encoding="utf-8")
        # `az devops invoke` resolves `pullRequests` to the project-scoped location, which is
        # read-only (405 on PATCH); completion lives under the repository, reached by `az rest`.
        update = (f"{org}/{match['project']}/_apis/git/repositories/{match['repo']}"
                  f"/pullrequests/{number}?api-version=7.1")
        code, out, err = _az("rest", "--method=patch", f"--url={update}",
                             f"--resource={AZURE_DEVOPS_RESOURCE}", f"--body=@{path}",
                             "--output=json")
    if code != 0:
        late, _ = _read(route + ["--http-method=GET"], dict)
        if (late is not None and late.get("pullRequestId") == number
                and late.get("status") == "completed"):
            return already_merged(late)
        return finish("merge-refused", (err or out).strip())
    # Completion is asynchronous. Never retire a branch merely because PATCH was accepted.
    while True:
        done, message = _read(route + ["--http-method=GET"], dict)
        if done is None or done.get("pullRequestId") != number:
            return finish("merge-state", message or "completion unreadable")
        if (done.get("lastMergeSourceCommit") != source
                or done.get("targetRefName") != pr.get("targetRefName")):
            return finish("merge-state", "source commit or target changed during completion")
        if done.get("status") == "completed":
            return finish()
        if done.get("status") != "active" or done.get("mergeStatus") not in {
                "queued", "notSet", "succeeded"}:
            return finish("merge-refused", str(done.get("mergeFailureMessage") or
                                               "provider did not complete the pull request"))
        if time.monotonic() + POLL_S > deadline:
            return finish("pending", "completion queued; confirm MERGED before cleanup")
        time.sleep(POLL_S)
