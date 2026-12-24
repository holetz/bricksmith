"""`cq git preflight` — six deterministic questions answered before a run expands: is the spec
store writable, is the provider's type catalog there, does a push reach the remote, is the PR
route authenticated (`gh`, or `az` on an Azure DevOps origin), is the base branch's CI
available, and does the remote accept the reservation refs `refs/quenching/claims/*` (`claims`).

Read-only by default: the `claims` probe creates and deletes one ref on the remote, so it runs only
under `--probe-claims` (opt-in, CLI only — the MCP tool never publishes it) and otherwise reads
`skipped`. The other pushes use `--dry-run` onto a ref the remote does not have (`PROBE_REF`, with
`--force`), so a branch that is merely behind or diverged never reads as a refused write; a failed
probe carries the `reason` git's stderr names — `read-only` or `no-credentials` (`fail`), or
`unreachable` or `probe-failed` (`unknown`). CI is read with `gh run list` / `gh run view` (GitHub only:
on Azure DevOps `ci` is `unknown`), and no hook is
ever disabled or skipped. On Azure DevOps with `shared.git.integrationBranch`, `ci` also carries
`buildPolicy` (`git/build_policy.py`, two `az` reads) and anything but `present` lands in
`warnings`; no status and no `mergesAllowed` changes with it. Each check is `{id, status, message}` with status `ok`, `fail`,
`unknown` (could not answer, never promoted to ok) or `skipped`. `ci` also answers
`unavailable` when the latest finished run has jobs with no steps (a blocked runner or billing).

Exit 0 no check failed or is unavailable · 1 one did · 2 refusal (unknown remote)."""
from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

from quenching.common.config import azure_repository, declared_flow, find_repo_root
from quenching.common.git import git_timeout_s, timeout_message
from quenching.common.leak import shown_error
from quenching.common.output import FINDINGS, OK, emit, refuse
from quenching.common.remote import without_credentials
from quenching.common.tools import spawn_argv
from quenching.git import build_policy
from quenching.git.base import resolve_base
from quenching.git.push import remote_probe
from quenching.specs.backends.base import BackendRefusal
from quenching.specs.backends.git import STORE_BRANCH
from quenching.specs.config import load_config

BAD = {"fail", "unavailable"}


def _tool(cwd: str, *argv: str) -> tuple[int, str, str]:
    seconds = git_timeout_s()
    try:
        done = subprocess.run(spawn_argv(list(argv)), cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=seconds, env={**os.environ, "LC_ALL": "C", "GIT_TERMINAL_PROMPT": "0"})
    except subprocess.TimeoutExpired:
        tool = os.path.splitext(os.path.basename(argv[0]))[0]
        return 124, "", timeout_message(argv[1:], seconds).replace("git", tool, 1)
    except OSError as e:
        return 127, "", shown_error(str(e))
    return done.returncode, done.stdout, shown_error(done.stderr)


def _gh() -> str:
    """The `gh` to run, resolved as `which` does: on Windows a bare name only reaches `gh.exe`,
    so a `gh.cmd`/`gh.bat` shim on PATH would read as `gh unavailable`."""
    return shutil.which("gh") or "gh"


def _check(cid: str, status: str, message: str, **extra) -> dict:
    return {"id": cid, "status": status, "message": message, **extra}


PROBE_REF = "refs/heads/quenching-preflight-probe"
_READ_ONLY = ("permission", "denied", "403", "not allowed", "protected")
_NO_CREDENTIALS = ("could not read username", "authentication", "terminal prompts disabled", "401",
                   "publickey")
_UNREACHABLE = ("could not resolve", "unable to access", "connection", "timed out")


def _push_reason(code: int, err: str) -> str:
    """Credentials and refusals first: a forge's 401/403 arrives wrapped in "unable to access"."""
    text = err.lower()
    if code in (124, 127):
        return "unreachable"
    for reason, words in (("no-credentials", _NO_CREDENTIALS), ("read-only", _READ_ONLY),
                          ("unreachable", _UNREACHABLE)):
        if any(word in text for word in words):
            return reason
    return "probe-failed"


def _dry_push(cwd: str, remote: str, source: str) -> tuple[str, str, str | None]:
    """Whether `remote` accepts a write, asked of a ref it does not have: no fast-forward rule
    applies there, so only a refused or unreachable remote can fail the probe."""
    code, _out, err = _tool(cwd, "git", "push", "--dry-run", "--porcelain", "--force", "--",
                            remote, f"{source}:{PROBE_REF}")
    if code == 0:
        return "ok", "", None
    reason = _push_reason(code, err)
    return ("fail" if reason in ("read-only", "no-credentials") else "unknown"), err.strip(), reason


def _claims(cwd: str, remote: str) -> dict:
    """Whether `remote` accepts the reservation refs: one `refs/quenching/claims/<probe>` is
    created and deleted with the same compare-and-swap a real reservation uses, so a server that
    refuses refs outside `heads/tags` fails here and not in the middle of a round."""
    from quenching.specs import claims

    probe = f"preflight-probe-{secrets.token_hex(4)}"
    try:
        store = claims.Store(cwd, remote)
        if store.scope == "local":
            return _check("claims", "skipped", f"no remote {remote}: the reservation is local")
        sha = store.make(claims.new_lease(probe, "preflight:probe", None, 1, claims.now()))
        if not store.swap(probe, sha, None):
            return _check("claims", "unknown", "the probe ref already existed; nothing proven")
    except BackendRefusal as exc:
        return _check("claims", "skipped", exc.err["message"])
    except claims.ClaimError as e:
        reason = _push_reason(1, str(e))
        return _check("claims", "unknown" if reason == "unreachable" else "fail",
                      f"{remote} does not accept refs/quenching/claims/* ({reason}): {e}",
                      reason=reason)
    try:
        deleted = store.swap(probe, None, sha)
    except claims.ClaimError as e:
        deleted = False
        message = str(e)
    else:
        message = "the probe moved under us"
    if not deleted:
        return _check("claims", "fail", f"the probe refs/quenching/claims/{probe} was created "
                                        f"but not deleted ({message}): remove it by hand")
    return _check("claims", "ok", f"{remote} accepts refs/quenching/claims/* (probe created and "
                                  "deleted with a compare-and-swap)")


def _claims_or_skipped(cwd: str, remote: str, probe: bool) -> dict:
    """The reservation probe writes to the remote, so the default preflight does not run it."""
    if not probe:
        return _check("claims", "skipped", "not probed: pass --probe-claims to create and delete "
                                           "one refs/quenching/claims/* ref on the remote")
    return _claims(cwd, remote)


def _store(cwd: str, remote: str, backend: str) -> dict:
    if backend != "git":
        return _check("store", "unknown", f"backend {backend} is not probed")
    ref = f"refs/heads/{STORE_BRANCH}"
    if _tool(cwd, "git", "rev-parse", "--verify", "--quiet", ref)[0] == 0:
        status, why, reason = _dry_push(cwd, remote, ref)
        return _check("store", status, "store branch accepts a push (dry-run)"
                      if status == "ok" else f"store push ({reason}): {why or 'unreachable'}",
                      reason=reason)
    code, _out, err = _tool(cwd, "git", "ls-remote", "--exit-code", remote, ref)
    if code == 0:
        return _check("store", "ok", "store branch exists on the remote; no local copy to dry-run")
    if code == 2:
        return _check("store", "fail", f"no {STORE_BRANCH} branch locally or on {remote}")
    return _check("store", "unknown", err.strip() or "remote unreadable")


def _types(backend: str) -> dict:
    if backend == "git":
        return _check("types", "skipped", "the git store has no type catalog")
    return _check("types", "unknown", f"backend {backend} catalog is not probed")


def _hooks(cwd: str) -> list[str]:
    code, out, _err = _tool(cwd, "git", "rev-parse", "--git-path", "hooks")
    path = out.strip()
    cfg = _tool(cwd, "git", "config", "core.hooksPath")[1].strip()
    base = cfg or path
    if not os.path.isabs(base):
        base = os.path.join(cwd, base)
    return [h for h in ("pre-commit", "pre-push")
            if os.access(os.path.join(base, h), os.X_OK)] if code == 0 else []


def _push(cwd: str, remote: str) -> dict:
    code, out, _err = _tool(cwd, "git", "symbolic-ref", "--quiet", "HEAD")
    if code != 0:
        return _check("push", "unknown", "detached HEAD: no branch to dry-run")
    status, why, reason = _dry_push(cwd, remote, out.strip())
    return _check("push", status,
                  ("push reaches the remote (dry-run); a passing dry-run does not prove the "
                   "pre-push hook passes — the hook runs at the real push, and is never skipped")
                  if status == "ok" else f"push ({reason}): {why or 'unreachable'}",
                  reason=reason, hooks=_hooks(cwd), noVerify=False)


def _gh_auth(cwd: str, provider: str | None) -> dict:
    """The PR route's authentication: `gh` on GitHub, `az` on an Azure DevOps origin. The id
    stays `ghAuth` on both, because the autopilot reads it by that name."""
    if provider == "azure-boards":
        code, _out, err = _tool(cwd, "az", "repos", "pr", "list", "--status=all", "--top=1",
                                *azure_repository(cwd), "--output=json")
        if code in (124, 127):
            return _check("ghAuth", "unknown", err.strip() or "az unavailable")
        return _check("ghAuth", "ok" if code == 0 else "fail",
                      "az reaches the Azure DevOps PRs" if code == 0
                      else f"az does not reach the Azure DevOps PRs: {err.strip()}".rstrip(": "))
    code, _out, err = _tool(cwd, _gh(), "auth", "status")
    if code in (124, 127):
        return _check("ghAuth", "unknown", err.strip() or "gh unavailable")
    return _check("ghAuth", "ok" if code == 0 else "fail",
                  "gh is authenticated" if code == 0 else "gh is not authenticated")


CI_CACHE_FILE = os.path.join(".quenching", "git-ci-cache.json")
CI_CACHE_TTL_S = 24 * 3600


def _ci_cache_path(cwd: str) -> str:
    return os.path.join(find_repo_root(cwd) or cwd, CI_CACHE_FILE)


def _ci_cache_read(cwd: str, run_id: str) -> str | None:
    """The cached verdict (`ok` or `unavailable`) of one finished run: a completed run is
    immutable, so its id is the whole key."""
    try:
        with open(_ci_cache_path(cwd), encoding="utf-8") as fh:
            entry = json.load(fh).get(run_id)
    except (OSError, ValueError, AttributeError):
        return None
    if (isinstance(entry, dict) and entry.get("status") in ("ok", "unavailable")
            and time.time() - float(entry.get("at", 0)) <= CI_CACHE_TTL_S):
        return entry["status"]
    return None


def _ci_cache_write(cwd: str, run_id: str, status: str) -> None:
    path = _ci_cache_path(cwd)
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    data = {k: v for k, v in data.items()
            if isinstance(v, dict) and time.time() - float(v.get("at", 0)) <= CI_CACHE_TTL_S}
    data[run_id] = {"status": status, "at": time.time()}
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)
    except OSError:
        pass


def _ci_verdict(base: str, status: str) -> dict:
    if status == "unavailable":
        return _check("ci", "unavailable",
                      f"the latest finished run on {base} ran no steps: CI is not executing")
    return _check("ci", "ok", f"CI on {base} ran steps in its latest finished run")


def _azure_ci(cwd: str, integration: str | None, remote: str) -> dict:
    """Azure Pipelines runs are not read; with an integration branch, its build policy is."""
    message = "the CI probe reads GitHub Actions; Azure Pipelines is not read"
    if not integration:
        return _check("ci", "unknown", message)
    url = _tool(cwd, "git", "remote", "get-url", "--", remote)[1].strip()
    verdict = build_policy.read(_tool, cwd, url, integration)
    text, warning = build_policy.describe(verdict, url, integration)
    return _check("ci", "unknown", f"{message}; {text}", buildPolicy=verdict,
                  **({"warning": warning} if warning else {}))


def _ci_probe(cwd: str, base: str, provider: str | None, integration: str | None = None,
              remote: str = "origin") -> tuple[dict, bool]:
    """The `ci` check, and whether `gh run list` answered (which also proves `gh` authenticated)."""
    if provider == "azure-boards":
        return _azure_ci(cwd, integration, remote), False
    gh = _gh()
    code, out, err = _tool(cwd, gh, "run", "list", "--branch", base, "--limit", "3",
                           "--json", "databaseId,status,conclusion")
    if code != 0:
        return _check("ci", "unknown", err.strip() or "gh run list failed"), False
    try:
        runs = json.loads(out or "[]")
        done = [r for r in runs if r.get("status") == "completed"]
    except (json.JSONDecodeError, AttributeError):
        return _check("ci", "unknown", "gh run list returned an unreadable payload"), True
    if not done:
        return _check("ci", "unknown", f"no finished run on {base}"), True
    run_id = str(done[0].get("databaseId"))
    cached = _ci_cache_read(cwd, run_id)
    if cached:
        return _ci_verdict(base, cached), True
    code, out, err = _tool(cwd, gh, "run", "view", run_id, "--json", "jobs")
    try:
        jobs = json.loads(out)["jobs"] if code == 0 else None
    except (json.JSONDecodeError, KeyError, TypeError):
        jobs = None
    if not isinstance(jobs, list):
        return _check("ci", "unknown", err.strip() or "gh run view returned no jobs"), True
    verdict = "ok" if any(isinstance(j, dict) and j.get("steps") for j in jobs) else "unavailable"
    _ci_cache_write(cwd, run_id, verdict)
    return _ci_verdict(base, verdict), True


def _ci(cwd: str, base: str, provider: str | None) -> dict:
    return _ci_probe(cwd, base, provider)[0]


def _ci_and_auth(cwd: str, base: str, provider: str | None, integration: str | None = None,
                 remote: str = "origin") -> tuple[dict, dict]:
    """`ci` and `ghAuth` from one `gh run list`: a list that answered proves `gh` is
    authenticated, so `gh auth status` runs only when it did not."""
    ci, listed = _ci_probe(cwd, base, provider, integration, remote)
    if listed:
        return ci, _check("ghAuth", "ok", "gh is authenticated")
    return ci, _gh_auth(cwd, provider)


def cmd_preflight(args) -> int:
    cwd = os.getcwd()
    if remote_probe(cwd, args.remote) is not True:
        return refuse({"code": "git-preflight-remote-unknown",
                       "message": f"not a configured remote: {without_credentials(args.remote)}"}, args.json)
    cfg = load_config(find_repo_root(cwd))
    backend = cfg.get("backend") or "git"
    base, _default = resolve_base(cwd, host_default=False)
    provider = cfg.get("provider")
    with ThreadPoolExecutor(max_workers=4) as pool:
        store = pool.submit(_store, cwd, args.remote, backend)
        push = pool.submit(_push, cwd, args.remote)
        ci_auth = pool.submit(_ci_and_auth, cwd, base, provider, declared_flow(cfg)[0],
                              args.remote)
        reserve = pool.submit(_claims_or_skipped, cwd, args.remote, args.probe_claims)
        ci, auth = ci_auth.result()
        checks = [store.result(), _types(backend), push.result(), auth, ci, reserve.result()]
    bad = [c["id"] for c in checks if c["status"] in BAD]
    ci = next(c for c in checks if c["id"] == "ci")
    from quenching.config.ci import read as read_ci_enforce

    enforce, ci_warnings = read_ci_enforce(cwd)
    # `off` merges on the local gate with checks pending, so a CI that executes no steps does not
    # stop it; every other value needs the PR's own checks to run.
    merges = ci["status"] != "unavailable" or enforce == "off"
    lines = [f"{c['id']}: {c['status']} — {c['message']}" for c in checks]
    warnings = [c["warning"] for c in checks if c.get("warning")]
    lines += [f"warning: {w}" for w in warnings]
    lines.append(f"ciEnforce: {enforce}")
    lines.append("merges: " + ("allowed" if merges else "none planned (CI unavailable)"))
    emit(args.json, {"ok": not bad, "base": base, "remote": args.remote, "checks": checks,
                     "failed": bad, "mergesAllowed": merges, "plannedMerges": merges,
                     "ciEnforce": enforce, "ciWarnings": ci_warnings, "warnings": warnings},
         "\n".join(lines))
    return FINDINGS if bad else OK
