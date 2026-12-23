"""`cq git release status` — where a release stands, read from durable signals (spec 2701).

A release runs up to five stages: `select`, `test`, `promote`, `publish` and `return`. The
configuration turns each one on, and nothing records its progress: the verb reads what the stages
leave behind, so any session resumes a release from the answer.

* `select` (`shared.git.promotion: selective`): the release spec has members, or one spec was given.
* `test` (`specs.release.testCost` or `run`, under the integration flow, on a store that holds
  artifacts): `test-cost.json`, `testCost.by`, and `testCost.actual` (without a declared
  `testCost`, `verdict: pass`); no member reopened. A release already promoted counts as tested.
* `promote` (integration flow): every member carries `released.date`; without a spec, the primary
  holds what the integration branch carries.
* `publish` (`specs.release.publish`, else `CHANGELOG.md` on the base or the primary): every
  member's `released.version` is a tag of the remote, or nothing on the primary follows its last
  version tag.
* `return` (integration flow): the integration branch holds the primary, the release's window is
  closed and the release spec is archived.

A stage counts as done only when every enabled stage before it is, so the previous release's tag
never reads as this one's; `signal` keeps what was seen either way. `next` is the first enabled
stage not done, None when the release is over.

It fetches `<remote>` and reads its refs, the window (always on `origin`, where it lives) and the
store; it writes nothing else. A git call that fails is a refusal, never an answer: an empty output
read as "no commit after the tag" would call a release over.

Exit 0 ok · 1 the configuration asks for a stage that cannot run (`findings`) · 2 refusal."""
from __future__ import annotations

import os
import re

from quenching.common.config import GitFlowRefusal, load_config, resolve_promotion
from quenching.common.git import _git, _git_run
from quenching.common.output import FINDINGS, OK, REFUSAL, emit, emit_err
from quenching.git import window
from quenching.git.base import branch_flow
from quenching.git.inventory import TRAILER_RE, InventoryRefusal, build_inventory
from quenching.git.release import CHANGELOG, VERSION_RE
from quenching.specs.backends import open_backend
from quenching.specs.backends.base import BackendRefusal, SpecBackend
from quenching.specs.commands.testcost import ARTIFACT
from quenching.specs.members import read_members
from quenching.specs.parse.epics import parse_items
from quenching.specs.parse.records import record_of
from quenching.specs.selective import load_release_stages

RELEASE_TITLE = re.compile(r"Release \d{4}-\d{2}-\d{2}\b")


class StatusRefusal(Exception):
    def __init__(self, code: str, message: str, **extra) -> None:
        super().__init__(message)
        self.err = {"code": code, "exit": REFUSAL, "message": message, **extra}


def _ask(repo: str, *argv: str, answers: tuple[int, ...] = (0,)) -> tuple[int, str]:
    """`(exit code, stdout)` of a git call whose exit code is one of `answers`; any other, a missing
    git and a timeout included, raises: git did not answer."""
    code, out, err = _git_run(repo, *argv)
    if code not in answers:
        raise StatusRefusal("git-release-git-failed",
                            f"git {argv[0]} failed: {(err or out).strip() or f'exit {code}'}")
    return code, out


def _contained(repo: str, inner: str, outer: str) -> bool:
    return _ask(repo, "merge-base", "--is-ancestor", inner, outer, answers=(0, 1))[0] == 0


def _remote_refs(repo: str, remote: str) -> tuple[set[str], dict[str, str]]:
    """`(branches, {version tag: commit})` as `remote` holds them now."""
    code, out, err = _git_run(repo, "ls-remote", "--heads", "--tags", "--", remote)
    if code != 0:
        raise StatusRefusal("git-release-remote-unreadable",
                            f"git could not read the refs of {remote}: {err.strip()}")
    heads, tags = set(), {}
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        if ref.startswith("refs/heads/"):
            heads.add(ref[len("refs/heads/"):])
        elif ref.startswith("refs/tags/"):
            # An annotated tag comes twice; the peeled line, `^{}`, is second and names the commit.
            name = ref[len("refs/tags/"):].removesuffix("^{}")
            if VERSION_RE.match(name):
                tags[name] = sha
    return heads, tags


def _last_tag(repo: str, release: str, tags: dict[str, str]) -> tuple[str | None, int | None]:
    """The version tag nearest to the tip of `release`, and how many commits follow it there."""
    by_sha = {sha: name for name, sha in sorted(tags.items())}
    for sha in _ask(repo, "rev-list", "--topo-order", release)[1].split():
        if sha in by_sha:
            return by_sha[sha], int(_ask(repo, "rev-list", "--count", f"{sha}..{release}")[1])
    return None, None


def _promotion_branch(repo: str, remote: str, flow: dict, heads: set[str],
                      wanted: dict[str, set[str]]) -> tuple[str | None, list[str]]:
    """The branch of `remote` that carries copies of every spec in `wanted` (`{spec: pending
    shas}`), and the pending commits it does not carry: a fix not brought yet, or an empty copy."""
    if not wanted:
        return None, []
    refs = [f"^refs/remotes/{remote}/{flow[key]}" for key in ("releaseBranch", "base")]
    found = []
    for head in sorted(heads - {flow["releaseBranch"], flow["base"]}):
        _code, out = _ask(repo, "log", "--grep=cherry picked from commit", "--format=%B",
                          f"refs/remotes/{remote}/{head}", *refs, "--")
        copied = set(TRAILER_RE.findall(out))
        if all(copied & shas for shas in wanted.values()):
            found.append((sorted(set().union(*wanted.values()) - copied), head))
    if not found:
        return None, []
    missing, head = min(found, key=lambda row: (len(row[0]), row[1]))
    return head, missing


def _member(key: str, info: dict | None) -> dict:
    released = record_of(info, "released") if info else {}
    return {"spec": key, "phase": info["phase"] if info else None,
            "date": released.get("date"), "version": released.get("version")}


def _conductor(repo: str, spec: str) -> dict:
    """The spec that conducts the release: a composite (the release spec), or the one spec that
    conducts its own."""
    backend, error = open_backend(repo)
    if error:
        raise BackendRefusal(error)
    info = backend.read_specs([spec]).get(spec)
    if info is None:
        raise StatusRefusal("git-release-spec-unknown", f"no spec with id '{spec}'", spec=spec)
    keys = [item["spec"] for item in parse_items(info) if item["spec"]]
    title = str(info["frontmatter"].get("title") or "")
    composite = bool(keys) or bool(RELEASE_TITLE.match(title))
    if composite:
        found, _unreadable = read_members(backend, keys, repo)
        members = [_member(key, found.get(key)) for key in keys]
    else:
        members = [_member(spec, info)]
    return {"info": info, "backend": backend, "composite": composite, "members": members}


def _holds_artifacts(repo: str) -> bool:
    backend, error = open_backend(repo)
    if error:
        raise BackendRefusal(error)
    return type(backend).list_artifacts is not SpecBackend.list_artifacts


def _enabled(repo: str, remote: str, flow: dict, promotion: str,
             config: dict) -> tuple[dict[str, tuple[bool, str]], list[dict]]:
    """`{stage: (enabled, why)}` in order, and what the configuration asks for in vain."""
    integration = flow["flow"] == "integration"
    findings = []
    asked = [f"specs.release.{key}" for key in ("testCost", "run") if config[key]]
    test = (bool(asked), f"{' and '.join(asked)} declared" if asked
            else "neither specs.release.testCost nor specs.release.run is declared")
    if asked and not integration:
        test = (False, "the trunk flow has no integration branch to test a release on")
        findings.append({"code": "git-release-test-trunk", "message": f"{asked[0]} is declared, "
                         "yet the test stage is off: it needs shared.git.integrationBranch"})
    elif asked and not _holds_artifacts(repo):
        test = (False, f"this spec store holds no artifacts ({ARTIFACT})")
        findings.append({"code": "git-release-test-no-artifacts",
                         "message": f"{asked[0]} is declared, yet the test stage is off: this spec "
                                    f"store cannot hold {ARTIFACT}; only `backend: git` does"})
    flow_why = f"{flow['flow']} flow"
    if config["publish"] is not None:
        publish = (config["publish"], f"specs.release.publish is {str(config['publish']).lower()}")
    else:
        holds = any(_ask(repo, "ls-tree", "--name-only", f"{remote}/{branch}", "--", CHANGELOG)[1].strip()
                    for branch in (flow["base"], flow["releaseBranch"]))
        publish = (holds, f"{CHANGELOG} {'exists' if holds else 'does not exist'}")
    return {"select": (promotion == "selective", f"shared.git.promotion is {promotion}"
                       if integration else flow_why),
            "test": test, "promote": (integration, flow_why), "publish": publish,
            "return": (integration, flow_why)}, findings


def _signals(repo: str, remote: str, refs: tuple[set[str], dict[str, str]], cfg: dict, flow: dict,
             config: dict, conductor: dict | None) -> dict[str, tuple[bool, dict]]:
    """`{stage: (its own signal is there, what was seen)}`, whatever is enabled."""
    heads, tags = refs
    release, base = f"{remote}/{flow['releaseBranch']}", f"{remote}/{flow['base']}"
    opened = window.read(repo)[1] if flow["flow"] == "integration" else None
    holder = opened["spec"] if opened else None
    members = conductor["members"] if conductor else []
    ids = [row["spec"] for row in members]
    pending = {row["spec"]: {c["sha"] for c in row["commits"]}
               for row in build_inventory(repo, cfg, flow, remote)["specs"]
               if row["spec"] in ids} if members else {}
    branch, missing = _promotion_branch(repo, remote, flow, heads, pending)

    signals = {"select": (bool(members), {"members": ids})}
    if members:
        promoted = all(row["date"] for row in members)
        seen = {"branch": branch, "missing": missing, "waiting": sorted(pending),
                "pr": record_of(conductor["info"], "pr").get("url") if conductor["composite"] else None,
                "unreleased": [row["spec"] for row in members if not row["date"]]}
    else:
        same = _ask(repo, "diff", "--quiet", release, base, "--", answers=(0, 1))[0] == 0
        promoted = not conductor and (same or _contained(repo, base, release))
        seen = {"ahead": not promoted}
    signals["promote"] = (promoted, seen)

    if conductor:
        cost = record_of(conductor["info"], "testCost")
        table = _holds_artifacts(repo) and any(
            row["name"] == ARTIFACT
            for row in conductor["backend"].list_artifacts(conductor["info"]["id"]))
        reopened = [row["spec"] for row in members if row["phase"] != "archive"]
        ran = (cost.get("actual") is not None if config["testCost"]
               else cost.get("verdict") == "pass")
        signals["test"] = (promoted or bool(table and cost.get("by") and ran and not reopened),
                           {"table": table, "approvedBy": cost.get("by"),
                            "verdict": cost.get("verdict"), "actual": cost.get("actual"),
                            "branch": branch, "window": holder, "reopened": reopened})
    else:
        signals["test"] = (False, {})

    tag, after = _last_tag(repo, release, tags)
    versions = [row["version"] for row in members]
    signals["publish"] = (after == 0 or bool(versions) and all(v in tags for v in versions),
                          {"tag": tag, "commitsAfter": after,
                           "unstamped": [row["spec"] for row in members if not row["version"]]})

    held = holder == str(conductor["info"]["id"]) if conductor else holder is not None
    closed = not (conductor and conductor["composite"]) or conductor["info"]["phase"] == "archive"
    holds = _contained(repo, release, base)
    signals["return"] = (holds and not held and closed,
                         {"contained": holds, "window": holder, "specClosed": closed})
    return signals


def release_status(repo: str, remote: str, spec: str | None) -> dict:
    """The payload; raises `StatusRefusal`, or the refusal of what it reads."""
    config, error = load_release_stages(repo)
    if config is None:
        raise StatusRefusal(**{k: v for k, v in error.items() if k != "exit"})
    if remote not in _ask(repo, "remote")[1].split():
        raise StatusRefusal("git-release-remote-unknown", f"no remote named {remote!r}")
    refs = _remote_refs(repo, remote)   # before the fetch, so every branch read here is fetched
    code, _out, err = _git_run(repo, "fetch", "--quiet", "--no-tags", "--", remote)
    if code != 0:
        raise StatusRefusal("git-release-fetch-failed", f"could not fetch {remote}: {err.strip()}")
    cfg = load_config(repo, detect_provider_info=False)
    flow = branch_flow(repo, cfg, remote=remote)
    promotion = resolve_promotion(cfg, flow)
    if not _git(repo, "rev-parse", "--verify", "--quiet",
                f"refs/remotes/{remote}/{flow['releaseBranch']}").strip():
        raise StatusRefusal("git-release-primary-missing",
                            f"{remote} has no branch {flow['releaseBranch']}",
                            remedy="declare shared.git.releaseBranch")
    enabled, findings = _enabled(repo, remote, flow, promotion, config)
    conductor = _conductor(repo, spec) if spec else None
    signals = _signals(repo, remote, refs, cfg, flow, config, conductor)
    stages, reached = [], True
    for name, (on, why) in enabled.items():
        own, seen = signals[name]
        done = on and reached and own
        reached = reached and (done or not on)
        stages.append({"name": name, "enabled": on, "why": why, "done": done, "signal": seen})
    return {"ok": not findings, "spec": spec,
            "members": conductor["members"] if conductor else [],
            "flow": flow["flow"], "promotion": promotion, "base": flow["base"],
            "releaseBranch": flow["releaseBranch"], "stages": stages,
            "next": next((s["name"] for s in stages if s["enabled"] and not s["done"]), None),
            "settings": {k: config[k] for k in ("testIndex", "executorRoot", "run",
                                                "workItemType")},
            "findings": findings}


def _human(payload: dict) -> str:
    lines = [f"{'done' if s['done'] else 'open' if s['enabled'] else 'off':<5} {s['name']:<8} "
             f"{s['why']}" for s in payload["stages"]]
    lines.append(f"next: {payload['next'] or 'nothing: the release is over'}")
    return "\n".join([*lines, *(f"finding: {f['message']}" for f in payload["findings"])])


def cmd_status(args) -> int:
    repo = _git(os.getcwd(), "rev-parse", "--show-toplevel").strip()
    if not repo:
        return emit_err(args.json, {"code": "git-release-no-repo", "exit": REFUSAL,
                                    "message": "not inside a git repository"})
    try:
        payload = release_status(repo, args.remote, str(args.spec) if args.spec else None)
    except (StatusRefusal, GitFlowRefusal, InventoryRefusal, BackendRefusal) as exc:
        return emit_err(args.json, exc.err)
    except window.WindowError as exc:
        return emit_err(args.json, {"code": "git-window-git", "exit": REFUSAL, "message": str(exc)})
    emit(args.json, payload, _human(payload))
    return FINDINGS if payload["findings"] else OK
