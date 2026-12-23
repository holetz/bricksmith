"""`cq git base` — the base-branch chain, and the second fact every PR/merge caller needs
before deciding whether `pr:`/`merge:` are read on demand or still a required stamp.

Reuses `resolve_flow` from the common configuration module rather than a second copy of the
chain: `shared.git.integrationBranch`, else `origin/HEAD -> init.defaultBranch -> main`, does not
change with which pillar asks, only the git facts fed into it do.

MEASURED for GitHub: a PR whose base is not the repository's own default branch never
populates `closingIssuesReferences`, even with `Closes #<n>` in the body — see
`/docs/external/tools/github-cli-measured-behaviour.md`. The Azure DevOps call below
follows the same shape on an unmeasured hypothesis (`## Design` §Quando o vínculo é lido de
volta, e quando não é of the `pilar-git-e-specs-agnosticas-ao-git` spec) until a live run
proves or breaks it — task 1.2 there is why it stays a hypothesis rather than a second
measurement."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time

from quenching.common.git import git_timeout_s, _git, origin_head_branch, short_branch
from quenching.common.output import emit, emit_err
from quenching.common.remote import azure_target
from quenching.common.config import (GitFlowRefusal, declared_flow, find_repo_root, load_config,
                                     resolve_flow, resolve_promotion)
from quenching.specs.backends.azure import _az_run
from quenching.specs.backends.base import BackendRefusal


def _origin_head_branch(cwd: str) -> str | None:
    return origin_head_branch(cwd)


def _init_default_branch(cwd: str) -> str | None:
    return _git(cwd, "config", "init.defaultBranch").strip() or None


def _remote_head_branch(cwd: str, remote: str) -> str | None:
    if remote == "origin":
        return _origin_head_branch(cwd)
    ref = _git(cwd, "symbolic-ref", f"refs/remotes/{remote}/HEAD").strip()
    prefix = f"refs/remotes/{remote}/"
    if not ref.startswith(prefix):
        return None
    return ref[len(prefix):] or None


def _remote_carries(cwd: str, remote: str, branch: str) -> bool | None:
    """Whether `remote`'s tracking refs hold `branch`; `None` when `remote` is not configured."""
    if not _git(cwd, "config", "--get", f"remote.{remote}.url").strip():
        return None
    return bool(_git(cwd, "rev-parse", "--verify", "--quiet",
                     f"refs/remotes/{remote}/{branch}").strip())


def branch_flow(cwd: str, cfg: dict | None = None, remote: str = "origin") -> dict:
    """`{flow, base, releaseBranch}` for the checkout at `cwd`; raises `GitFlowRefusal`."""
    if cfg is None:
        cfg = load_config(cwd, detect_provider_info=False)
    integration, _release = declared_flow(cfg)
    carries = _remote_carries(cwd, remote, integration) if integration else None
    return resolve_flow(cfg, _remote_head_branch(cwd, remote), _init_default_branch(cwd), carries)


def _is_host_default(cwd: str, backend: str, base: str, origin: str = "") -> bool | None:
    """Whether `base` is the host's own default branch; on Azure, of the repository `origin` names.

    A host CLI that is missing, unauthenticated, or answers with no remote to name reads the
    same way `_git` reads git's own absence — as "unknown", not as an error.
    """
    if backend == "github":
        argv = ["gh", "repo", "view", "--json", "defaultBranchRef",
                "-q", ".defaultBranchRef.name"]
    elif backend == "azure-boards":
        found = azure_target(origin)
        target = ([f"--organization={found[0]}", f"--project={found[1]}",
                   f"--repository={found[2]}"] if found else [])
        try:
            code, stdout, _stderr = _az_run(
                cwd, "repos", "show", *target, "--query", "defaultBranch", "-o", "tsv")
        except BackendRefusal:
            return None
        if code != 0:
            return None
        default = short_branch(stdout.strip())
        return default == base if default else None
    else:
        return None
    try:
        out = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=git_timeout_s(), cwd=cwd)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    default = short_branch(out.stdout.strip())
    return default == base if default else None


CACHE_FILE = os.path.join(".quenching", "git-base-cache.json")
CACHE_TTL_S = 24 * 3600
_DIGEST_KEY_RE = re.compile(r"[0-9a-f]{64}\|")


def _cache_path(cwd: str) -> str:
    return os.path.join(find_repo_root(cwd) or cwd, CACHE_FILE)


def _cache_key(url: str, base: str) -> str:
    """The real URL compared by digest: the file never holds the credential a URL may carry."""
    return f"{hashlib.sha256(url.encode('utf-8', 'surrogateescape')).hexdigest()}|{base}"


def _read_cache(cwd: str) -> dict:
    try:
        with open(_cache_path(cwd), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _cached_default(cwd: str, key: str) -> bool | None:
    data = _read_cache(cwd)
    if not all(_DIGEST_KEY_RE.match(k) for k in data):
        # An older version keyed the file by the whole URL, credential included.
        _write_cache(cwd, data)
    entry = data.get(key)
    if not isinstance(entry, dict) or not isinstance(entry.get("isDefault"), bool):
        return None
    if time.time() - float(entry.get("at", 0)) > CACHE_TTL_S:
        return None
    return entry["isDefault"]


def _store_default(cwd: str, key: str, value: bool) -> None:
    _write_cache(cwd, {**_read_cache(cwd), key: {"isDefault": value, "at": time.time()}})


def _write_cache(cwd: str, data: dict) -> None:
    """Replace the cache file, keeping only the entries keyed by digest."""
    path = _cache_path(cwd)
    data = {k: v for k, v in data.items() if _DIGEST_KEY_RE.match(k)}
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)
    except OSError:
        pass


def _host_default_cached(cwd: str, backend: str, base: str) -> bool | None:
    """`_is_host_default`, remembered per remote URL and base: only a definite answer is kept."""
    url = _git(cwd, "config", "--get", "remote.origin.url").strip()
    if not url:
        return _is_host_default(cwd, backend, base)
    key = _cache_key(url, base)
    hit = _cached_default(cwd, key)
    if hit is not None:
        return hit
    value = _is_host_default(cwd, backend, base, url)
    if value is not None:
        _store_default(cwd, key, value)
    return value


def resolve_base(cwd: str, host_default: bool = True) -> tuple[str, bool | None]:
    """The base branch, and whether it is the host's own default — the one pair `git stale`
    (task 3.3) also needs, factored out so a second caller is an import rather than a second
    chain. A caller that discards the second value passes `host_default=False` and pays for no
    host call; the answer is `None` then. A declared flow that cannot resolve raises
    `GitFlowRefusal`."""
    cfg = load_config(cwd, detect_provider_info=host_default)
    base = branch_flow(cwd, cfg)["base"]
    if not host_default:
        return base, None
    return base, _host_default_cached(cwd, cfg.get("provider") or cfg.get("backend"), base)


def cmd_base(args) -> int:
    cwd = os.getcwd()
    cfg = load_config(cwd)
    try:
        flow = branch_flow(cwd, cfg)
        promotion = resolve_promotion(cfg, flow)
    except GitFlowRefusal as exc:
        return emit_err(args.json, exc.err)
    base = flow["base"]
    is_default = _host_default_cached(cwd, cfg.get("provider") or cfg.get("backend"), base)
    default_label = {True: "yes", False: "no", None: "unknown"}[is_default]
    human = (f"base: {base}\ndefault branch: {default_label}\nflow: {flow['flow']}\n"
             f"release branch: {flow['releaseBranch']}\npromotion: {promotion}")
    emit(args.json, {"ok": True, "base": base, "isDefault": is_default, "flow": flow["flow"],
                     "releaseBranch": flow["releaseBranch"], "promotion": promotion}, human)
    return 0
