"""`cq git worktree link` — materialise the target's declared shared paths; `cq git worktree add`
— cut a branch from the fetched remote base into a new worktree, then link it; `cq git worktree
adopt` — prepare a linked worktree the harness cut, without taking a slot. The reusable slots
(`acquire`, `release`, `slots`) live in `slots.py`.

The store is derived from git's common directory rather than from the checkout path.  Asking
for an absolute common directory is essential: a primary checkout otherwise answers with a
relative ``.git`` and would create a different sibling store depending on the caller's cwd.
"""
from __future__ import annotations

import os
import subprocess
import sys
from types import SimpleNamespace

from quenching.common.git import _git, _git_run
from quenching.common.config import load_config, namespace
from quenching.common.output import FINDINGS, emit, refuse
from quenching.common.paths import native_path
from quenching.git.audit import SAFE, _branch_ok, _commit, _run, _strip_remote
from quenching.git.ignored import _is_link, declared_regenerable, ignored_entries, undeclared
from quenching.git.push import remote_probe
from quenching.git.pull import _Quiet, _spec_vs_head
from quenching.specs.commands.fields import cmd_record
from quenching.specs.config import find_repo_root

def _repo_root(cwd: str) -> str:
    return native_path(_git(cwd, "rev-parse", "--show-toplevel").strip())


def _declared_relative(values) -> list[str]:
    """The repo-relative paths of one declared list, never absolute and never escaping the root."""
    if not isinstance(values, list):
        return []
    paths = []
    for value in values:
        if not isinstance(value, str) or not value.strip():
            continue
        relative = os.path.normpath(value.strip())
        if os.path.isabs(relative) or relative in (".", ".."):
            continue
        if relative.startswith(f"..{os.sep}"):
            continue
        paths.append(relative)
    return paths


def _declared_paths(config: dict) -> list[str]:
    return _declared_relative(namespace(config, "shared").get("sharedPaths"))


def _store_names(repo: str, relative: str) -> tuple[str, str] | None:
    """`(store, legacy)`: the sibling store of `relative` and the name it had before the leading
    dots were dropped (`.tmp` was `<repo>..tmp`, is `<repo>.tmp`); equal when nothing changed."""
    common = _git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
    if not common:
        return None
    legacy = relative.replace(os.sep, ".")
    name = legacy.lstrip(".") or legacy
    base = os.path.dirname(native_path(common))
    return f"{base}.{name}", f"{base}.{legacy}"


def _migrate_store(store: str, legacy: str) -> str | None:
    """Rename the legacy sibling store to its new name, when only the legacy one exists; the
    path it came from, or None when there was nothing to move. Both present → FileExistsError,
    and nothing is touched."""
    if legacy == store or not os.path.lexists(legacy):
        return None
    if os.path.lexists(store):
        raise FileExistsError(store)
    os.rename(legacy, store)
    return legacy


def _link_path(repo: str, relative: str) -> str:
    return os.path.join(repo, relative)


def _make_link(store: str, link: str) -> None:
    """Point `link` at the directory `store`.

    Outside Windows: a symlink, and its error propagates. On Windows a junction comes first,
    since it needs no symlink privilege (WinError 1314): `_winapi.CreateJunction` with absolute
    native paths, then `cmd /c mklink /J`, then `os.symlink` last. When all three fail, the
    OSError raised names every cause, so the real one is never hidden behind the 1314."""
    if os.name != "nt":
        os.symlink(store, link, target_is_directory=True)
        return
    # `cmd` reads a `/` inside `C:/x` as a switch, and a junction needs an absolute target
    target, native_link = os.path.abspath(native_path(store)), native_path(link)
    causes = []
    try:
        import _winapi  # CPython stdlib, Windows only
        create = getattr(_winapi, "CreateJunction", None)
    except ImportError:
        create = None
    if create is None:
        causes.append("CreateJunction: unavailable")
    else:
        try:
            create(target, native_link)
            return
        except OSError as exc:
            causes.append(f"CreateJunction: {exc}")
    try:
        result = subprocess.run(["cmd", "/c", "mklink", "/J", native_link, target],
                                capture_output=True, text=True, encoding="utf-8", errors="replace")
    except OSError as exc:
        causes.append(f"mklink /J: {exc}")
    else:
        if result.returncode == 0:
            return
        output = (result.stderr or "").strip() or (result.stdout or "").strip()
        causes.append(f"mklink /J exited {result.returncode}: {output or '(no output)'}")
    try:
        os.symlink(store, link, target_is_directory=True)
        return
    except OSError as exc:
        causes.append(f"symlink: {exc}")
    raise OSError("no junction nor symlink could be created: " + "; ".join(causes))


def _remove_link(link: str) -> None:
    if os.path.islink(link):
        os.unlink(link)
    else:
        os.rmdir(link)


def _materialise(repo: str, relative: str, store: str) -> dict:
    link = _link_path(repo, relative)
    if _is_link(link):
        if os.path.realpath(link) == os.path.realpath(store):
            return {"path": relative, "store": store, "state": "unchanged"}
        _remove_link(link)
        _make_link(store, link)
        return {"path": relative, "store": store, "state": "repointed"}

    empty_directory = False
    if os.path.lexists(link):
        if os.path.isdir(link) and not os.listdir(link):
            empty_directory = True
        else:
            raise FileExistsError(link)

    os.makedirs(store, exist_ok=True)
    os.makedirs(os.path.dirname(link), exist_ok=True)
    if empty_directory:
        os.rmdir(link)
    _make_link(store, link)
    return {"path": relative, "store": store, "state": "created"}


def _ignore_warning(repo: str, relative: str) -> str | None:
    code, _stdout, _stderr = _git_run(repo, "check-ignore", "--quiet", "--", relative)
    if code == 0:
        return None
    return f"'{relative}' is not covered by git check-ignore"


def _link(repo: str) -> tuple[list[dict] | None, dict | None]:
    """The declared shared paths of `repo` materialised, or the refusal that stopped it."""
    config = load_config(repo)
    if config.get("migrationRefusal"):
        return None, config["migrationRefusal"]
    results = []
    for relative in _declared_paths(config):
        names = _store_names(repo, relative)
        if names is None:
            return None, {"code": "git-worktree-no-common-dir", "path": relative,
                          "message": "git could not resolve the repository's common directory"}
        store, legacy = names
        try:
            migrated = _migrate_store(store, legacy)
        except FileExistsError:
            return None, {"code": "git-worktree-store-conflict", "path": relative,
                          "store": store, "legacy": legacy,
                          "message": f"both the shared store '{store}' and its legacy name "
                                     f"'{legacy}' exist; merge them into '{store}' by hand and "
                                     "remove the legacy one, then link again"}
        except OSError as exc:
            return None, {"code": "git-worktree-store-migrate-failed", "path": relative,
                          "store": store, "legacy": legacy,
                          "message": f"could not rename '{legacy}' to '{store}': {exc}"}
        try:
            item = _materialise(repo, relative, store)
        except FileExistsError:
            return None, {"code": "git-worktree-path-not-empty", "path": relative,
                          "message": f"'{relative}' is a real path with content; merge it into "
                                     "the shared store by hand before linking it"}
        except OSError as exc:
            return None, {"code": "git-worktree-link-failed", "path": relative, "store": store,
                          "message": f"could not link '{relative}' to '{store}': {exc}"}
        if migrated:
            item["migratedFrom"] = migrated
        warning = _ignore_warning(repo, relative)
        if warning:
            item["warning"] = warning
        results.append(item)
    return results, None


def _link_lines(results: list[dict]) -> list[str]:
    human = []
    for item in results:
        line = f"{item['path']}: {item['state']} -> {item['store']}"
        if item.get("migratedFrom"):
            line += f" (renamed from {item['migratedFrom']})"
        if item.get("warning"):
            line += f" [warning: {item['warning']}]"
        human.append(line)
    return human


def _stamp_branch(spec: str, base: str, work: str) -> dict:
    """Merge the spec's `branch` record through the same function `cq specs record` runs."""
    quiet = _Quiet()
    ns = SimpleNamespace(spec=spec, name="branch", json=True,
                         set=[f"base={base}", f"work={work}"])
    try:
        code = cmd_record(ns, find_repo_root(os.getcwd()), quiet)
    except Exception as e:  # the worktree exists already: a stamp that blew up is reported
        return {"ok": False, "message": str(e)}
    if code != 0:
        return {"ok": False, "message": quiet.seen.get("message", f"record exited {code}")}
    return {"ok": True, "value": quiet.seen.get("value")}


def _setup(path: str) -> dict | None:
    """Run the new worktree's declared `worktreeSetup` once, with cwd inside it.

    The declaration is read from the worktree just cut — the fetched base, not the caller's tree —
    and is its own consent (git/isolation.md): it is printed verbatim before it runs, its output
    goes to stderr so `--json` stays parseable, and a failure is reported, never undone.

    The MCP server calls this verb in-process with `sys.stderr` held in memory, a stream with no
    descriptor a child can inherit: there the output is captured and written to it afterwards,
    so the setup runs the same from the CLI and from a tool call."""
    command = namespace(load_config(path), "shared").get("worktreeSetup")
    if not isinstance(command, str) or not command.strip():
        return None
    command = command.strip()
    print(f"setup: {command}", file=sys.stderr, flush=True)
    try:
        sys.stderr.fileno()
    except (AttributeError, OSError, ValueError):
        sink = None
    else:
        sink = sys.stderr
    try:
        done = subprocess.run(command, shell=True, cwd=path, stdin=subprocess.DEVNULL,
                              stdout=sink or subprocess.PIPE, stderr=sink or subprocess.STDOUT)
    except OSError as exc:
        return {"command": command, "exit": None, "ok": False, "message": str(exc)}
    if sink is None and done.stdout:
        sys.stderr.write(done.stdout.decode("utf-8", "replace"))
    return {"command": command, "exit": done.returncode, "ok": done.returncode == 0}


SETUP_MARKER = "quenching-setup"
_GLOB = set("*?[")


def _declared_regenerable(config: dict) -> list[str]:
    """`shared.regenerablePaths` as sanitized repo-relative paths, in declaration order.

    The projection links directories only, so an entry that is a pattern (`*.py[cod]`) is
    returned as is and skipped by the caller: whether it matches a file or a directory is a
    question only the filesystem answers, and this verb never copies a file. A leading `/` is
    the gitignore anchor at the root (`/data/`), so it is projected as the root path `data`."""
    values = namespace(config, "shared").get("regenerablePaths")
    if isinstance(values, list):
        values = [v.strip().lstrip("/\\") if isinstance(v, str) else v for v in values]
    return _declared_relative(values)


def _project_regenerable(worktree: str, primary: str, config: dict) -> list[dict]:
    """Symlink each declared regenerable directory the primary holds and the worktree lacks.

    `shared.regenerablePaths` is the target's own word that the path is disposable and
    rebuildable, which is exactly what makes sharing it safe. A path already present in the
    worktree — tracked content, or a tree the harness copied — is never replaced, and a pattern
    or a file is left to `worktreeSetup`."""
    results = []
    for relative in _declared_regenerable(config):
        source = os.path.join(primary, relative)
        target = os.path.join(worktree, relative)
        item = {"path": relative, "source": source}
        if any(char in relative for char in _GLOB):
            item["state"] = "pattern"
        elif os.path.lexists(target):
            item["state"] = "present"
        elif not os.path.isdir(source):
            item["state"] = "absent" if not os.path.lexists(source) else "not-a-directory"
        else:
            try:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                _make_link(source, target)
            except OSError as exc:
                item.update(state="failed", message=str(exc))
            else:
                item["state"] = "linked"
        results.append(item)
    return results


def _adopt_setup(worktree: str, gitdir: str, config: dict, no_setup: bool) -> tuple[dict | None, bool]:
    """Run the declared `worktreeSetup` once per worktree, or report it already ran.

    The marker lives in the worktree's own git dir, which git removes with the worktree, so a
    recycled path starts clean. A setup that fails writes no marker: the next session retries
    the tree it could not finish."""
    marker = os.path.join(gitdir, SETUP_MARKER)
    if os.path.isfile(marker):
        return None, True
    if no_setup:
        return None, False
    result = _setup(worktree)
    if result is not None and result.get("ok"):
        try:
            with open(marker, "w", encoding="utf-8") as stream:
                stream.write(f"{result.get('command', '')}\n")
        except OSError:
            pass
    return result, False


def _adopt_lines(payload: dict) -> list[str]:
    human = [f"adopted {payload['worktree']} on {payload['branch'] or '(detached)'}",
             f"base: {payload['base']} — inferred"]
    for item in payload["shared"]:
        human.append(f"shared {item['path']}: {item['state']}")
    linked = [item["path"] for item in payload["regenerable"] if item["state"] == "linked"]
    human.append("regenerable: " + (", ".join(linked) if linked else "none"))
    if payload.get("outsidePool"):
        human.append("outside the slot pool: no lock and no `branch:` record; spec work goes "
                     "through `cq git worktree acquire`")
    setup = payload.get("setup")
    if payload.get("alreadySetup"):
        human.append("setup: already ran in this worktree")
    elif setup is None:
        human.append("setup: none declared" if not payload.get("noSetup") else "setup: skipped")
    else:
        human.append(f"setup: {setup.get('command')} -> exit {setup.get('exit')}")
    return human


def _adopt(args) -> int:
    """Prepare a linked worktree the quenching flow did not cut, without taking a slot.

    The harness (VS Code's New Worktree, the Copilot CLI) opens a session with cwd already in
    its own worktree; adoption is what makes that tree usable — the declared `sharedPaths`, the
    declared regenerable directories linked from the primary checkout, and the `worktreeSetup`
    once. A slot is refused: its lock, release and reuse belong to `acquire`/`release`, and a
    slot already ran its setup."""
    cwd = native_path(args.path) if getattr(args, "path", None) else os.getcwd()
    if not os.path.isdir(cwd):
        return refuse({"code": "git-worktree-not-directory",
                        "message": f"not a directory: {cwd}"}, args.json)
    repo = _repo_root(cwd)
    if not repo:
        return refuse({"code": "git-worktree-not-repository",
                        "message": "the current directory is not inside a git repository"},
                       args.json)
    from quenching.git.slots import _default_base, _worktrees, is_outside_pool, is_slot_path
    trees = _worktrees(repo)
    primary = trees[0]["path"] if trees else repo
    worktree = native_path(repo)
    if os.path.realpath(worktree) == os.path.realpath(primary):
        return refuse({"code": "git-worktree-primary",
                        "message": "the checkout is the repository's primary checkout; there is "
                                   "no linked worktree to adopt"}, args.json)
    if is_slot_path(primary, worktree):
        return refuse({"code": "git-worktree-slot",
                        "message": "the checkout is a quenching slot; it belongs to "
                                   "`cq git worktree acquire`/`release`, not to adoption"},
                       args.json)
    branch = _git(worktree, "rev-parse", "--abbrev-ref", "HEAD").strip()
    if not branch or branch == "HEAD":
        branch = None
    base = _default_base(worktree, "origin")
    config = load_config(worktree)
    shared, refusal = _link(worktree)
    if refusal:
        return refuse(refusal, args.json)
    regenerable = _project_regenerable(worktree, primary, config)
    gitdir = native_path(_git(worktree, "rev-parse", "--path-format=absolute", "--git-dir").strip())
    setup, already = (_adopt_setup(worktree, gitdir, config, args.no_setup)
                      if gitdir else (None, False))
    payload = {
        "ok": True,
        "adopted": True,
        "worktree": worktree,
        "primary": primary,
        "branch": branch,
        "base": base,
        "baseInferred": True,
        "shared": shared,
        "regenerable": regenerable,
        "setup": setup,
        "alreadySetup": already,
        "noSetup": bool(args.no_setup),
        "outsidePool": is_outside_pool(primary, worktree),
    }
    emit(args.json, payload, "\n".join(_adopt_lines(payload)))
    return 0


def _add(args) -> int:
    """Cut `--branch` from `<remote>/<base>` into a new worktree at `--path`, then link it.

    Every git call is built here with `audit.SAFE`; the start point is resolved to a commit
    before `worktree add`, so the new branch has no upstream and a push without a destination
    never targets the base. Only a remote that does not exist falls back to the local base."""
    cwd = os.getcwd()
    missing = [f"--{k}" for k in ("path", "branch", "base") if not getattr(args, k)]
    if missing:
        return refuse({"code": "git-worktree-add-args",
                       "message": f"`worktree add` needs {', '.join(missing)}"}, args.json)
    path = os.path.abspath(args.path)
    if os.path.lexists(path):
        return refuse({"code": "git-worktree-path-exists", "path": path,
                       "message": f"the worktree path already exists: {path}"}, args.json)
    for label, value in (("branch", args.branch), ("base", args.base), ("remote", args.remote)):
        if not value or value.startswith("-") or not _branch_ok(cwd, value):
            return refuse({"code": "git-worktree-ref-invalid",
                           "message": f"{label} is not a usable name: {value}"}, args.json)
    args.base = _strip_remote(args.base, args.remote)
    if args.spec:
        bad = _spec_vs_head(args.spec, args.branch, by_name=False)
        if bad:
            return refuse({**bad, "code": bad["code"].replace("git-pr-", "git-worktree-")},
                          args.json)
    if _commit(cwd, f"refs/heads/{args.branch}") is not None:
        return refuse({"code": "git-worktree-branch-exists",
                       "message": f"the branch already exists: {args.branch}"}, args.json)
    has_remote = remote_probe(cwd, args.remote)
    if has_remote is None:
        return refuse({"code": "git-worktree-remote-unreadable",
                       "message": f"git could not read the remote: {args.remote}"}, args.json)
    if has_remote:
        code, _out, err = _git_run(cwd, *SAFE, "fetch", "--no-recurse-submodules", "--",
                                   args.remote, f"refs/heads/{args.base}")
        if code != 0:
            return refuse({"code": "git-worktree-fetch-failed",
                           "message": f"git fetch {args.remote} {args.base} failed: {err.strip()}"},
                          args.json)
        start_ref = f"refs/remotes/{args.remote}/{args.base}"
        sha = _commit(cwd, "FETCH_HEAD")
    else:
        start_ref = f"refs/heads/{args.base}"
        sha = _commit(cwd, start_ref)
    if sha is None:
        return refuse({"code": "git-worktree-ref-invalid",
                       "message": f"the base does not resolve to a commit: {start_ref}"}, args.json)
    code, _out, err = _git_run(cwd, *SAFE, "worktree", "add", "--no-track", "-b", args.branch,
                               "--", path, sha)
    if code != 0:
        return refuse({"code": "git-worktree-add-failed",
                       "message": f"git worktree add failed: {err.strip()}"}, args.json)
    results, refusal = _link(path)
    stamp = _stamp_branch(args.spec, args.base, args.branch) if args.spec else None
    setup = None if refusal or args.no_setup else _setup(path)
    payload = {"ok": refusal is None and (stamp is None or stamp["ok"])
                     and (setup is None or setup["ok"]),
               "path": path, "branch": args.branch, "base": args.base,
               "start": f"{args.remote}/{args.base}" if has_remote else args.base,
               "fromRemote": has_remote, "startSha": sha, "paths": results or [],
               "linkRefusal": refusal}
    if stamp:
        payload["branchRecord"] = stamp
    payload["setup"] = setup
    human = [f"worktree: {path}", f"branch: {args.branch} from {payload['start']} ({sha[:12]})"]
    if not has_remote:
        human.append(f"NO-REMOTE: {args.remote} is not configured; cut from the local {args.base}")
    human += _link_lines(results or [])
    if refusal:
        human.append(f"link refused: {refusal.get('message')}")
    if stamp:
        human.append(f"`branch` record stamped for spec {args.spec}" if stamp["ok"]
                     else f"`branch` record not stamped: {stamp['message']}")
    if setup:
        human.append(f"setup ran: {setup['command']}" if setup["ok"]
                     else f"setup failed (exit {setup['exit']}), the worktree stands: "
                          f"{setup['command']}")
    elif args.no_setup:
        human.append("setup skipped (--no-setup)")
    emit(args.json, payload, "\n".join(human))
    return 0 if payload["ok"] else FINDINGS


def _registered_worktrees(cwd: str) -> list[tuple[str, str | None]]:
    """(path, branch) of every worktree git registers, the primary checkout first."""
    code, out, _err = _git_run(cwd, *SAFE, "worktree", "list", "--porcelain")
    found: list[tuple[str, str | None]] = []
    path = branch = None
    for line in (out.splitlines() if code == 0 else []) + [""]:
        if line.startswith("worktree "):
            path = native_path(line[len("worktree "):])
        elif line.startswith("branch "):
            branch = line[len("branch "):].removeprefix("refs/heads/")
        elif not line and path is not None:
            found.append((path, branch))
            path = branch = None
    return found


def _retire(args) -> int:
    """Remove a merged spec's worktree and delete its branch with `branch -d`, never `-D`.

    Merged means the branch tip is an ancestor of `<remote>/<base>` (fetched here; the local base
    when the remote does not exist), because a PR merged through `gh` moves the remote base. Every
    preflight refusal (exit 2) happens before a write. The worktree goes first, since git will not
    delete a branch checked out in one; `worktree remove` runs without `--force`, so a dirty worktree
    stands, and is read before any write (exit 1, `dirty` lists the paths). A worktree holding
    ignored files that are not symlinks stands too (exit 1, `ignored` lists them) unless
    `shared.regenerablePaths` declares them regenerable or `--discard-ignored` is passed.
    `branch -d` compares the branch with its upstream when one is configured, so a published branch is
    deleted even while the local base is behind; with no upstream it compares with the checked-out
    HEAD and refuses when the local base is behind: the branch stands, exit 1."""
    cwd = os.getcwd()
    missing = [f"--{k}" for k in ("path", "branch", "base") if not getattr(args, k)]
    if missing:
        return refuse({"code": "git-worktree-retire-args",
                       "message": f"`worktree retire` needs {', '.join(missing)}"}, args.json)
    for label, value in (("branch", args.branch), ("base", args.base), ("remote", args.remote)):
        if not value or value.startswith("-") or not _branch_ok(cwd, value):
            return refuse({"code": "git-worktree-ref-invalid",
                           "message": f"{label} is not a usable name: {value}"}, args.json)
    args.base = _strip_remote(args.base, args.remote)
    if args.branch == args.base:
        return refuse({"code": "git-worktree-retire-base",
                       "message": f"the branch is the base: {args.branch}"}, args.json)
    registered = _registered_worktrees(cwd)
    want = os.path.realpath(args.path)
    match = [(p, b) for p, b in registered if os.path.realpath(p) == want]
    if not match:
        return refuse({"code": "git-worktree-retire-unregistered",
                       "message": f"not a worktree this repository registers: {args.path}"},
                      args.json)
    path, registered_branch = match[0]
    if want in (os.path.realpath(registered[0][0]), os.path.realpath(_repo_root(cwd))):
        return refuse({"code": "git-worktree-retire-primary",
                       "message": "the primary checkout, or the one this runs in, is never retired"},
                      args.json)
    if registered_branch != args.branch:
        return refuse({"code": "git-worktree-retire-mismatch",
                       "message": f"{args.path} holds {registered_branch or 'a detached HEAD'}, "
                                  f"not {args.branch}"}, args.json)
    has_remote = remote_probe(cwd, args.remote)
    if has_remote is None:
        return refuse({"code": "git-worktree-remote-unreadable",
                       "message": f"git could not read the remote: {args.remote}"}, args.json)
    if has_remote:
        code, _out, err = _git_run(cwd, *SAFE, "fetch", "--no-recurse-submodules", "--",
                                   args.remote, f"refs/heads/{args.base}")
        if code != 0:
            return refuse({"code": "git-worktree-fetch-failed",
                           "message": f"git fetch {args.remote} {args.base} failed: {err.strip()}"},
                          args.json)
        target, base_sha = f"{args.remote}/{args.base}", _commit(cwd, "FETCH_HEAD")
    else:
        target, base_sha = args.base, _commit(cwd, f"refs/heads/{args.base}")
    tip = _commit(cwd, f"refs/heads/{args.branch}")
    if base_sha is None or tip is None:
        return refuse({"code": "git-worktree-ref-invalid",
                       "message": "the base or the branch does not resolve to a commit"}, args.json)
    if _run(cwd, "merge-base", "--is-ancestor", tip, base_sha)[0] != 0:
        return refuse({"code": "git-worktree-retire-not-merged",
                       "message": f"{args.branch} is not merged into {target}; nothing was removed"},
                      args.json)
    payload = {"ok": False, "path": path, "branch": args.branch, "base": target,
               "worktreeRemoved": False, "branchDeleted": False}
    ignored = [] if args.discard_ignored else ignored_entries(path)
    if ignored:
        declared = declared_regenerable(load_config(_repo_root(cwd)))
        ignored = undeclared(path, ignored, declared)
    if ignored is None:
        return refuse({"code": "git-worktree-retire-status-failed",
                       "message": f"git status failed in {path}; nothing was removed"}, args.json)
    if ignored:
        payload.update(ignored=ignored, message=f"the worktree holds ignored files that removal "
                       f"would delete: {', '.join(ignored)}; pass --discard-ignored to remove anyway")
        emit(args.json, payload, f"worktree {path} kept: {payload['message']}")
        return FINDINGS
    code, out, _err = _git_run(path, *SAFE, "status", "--porcelain", "--untracked-files=all")
    if code != 0:
        return refuse({"code": "git-worktree-retire-status-failed",
                       "message": f"git status failed in {path}; nothing was removed"}, args.json)
    dirty = [line[3:] for line in out.splitlines()]
    if dirty:
        payload.update(dirty=dirty, message=f"the worktree has changes that removal would refuse: "
                       f"{', '.join(dirty)}")
        emit(args.json, payload, f"worktree {path} kept: {payload['message']}")
        return FINDINGS
    code, _out, err = _git_run(cwd, *SAFE, "worktree", "remove", "--", path)
    if code != 0:
        payload["message"] = err.strip()
        emit(args.json, payload, f"worktree {path} refused: {payload['message']}")
        return FINDINGS
    payload["worktreeRemoved"] = True
    code, _out, err = _git_run(cwd, *SAFE, "branch", "-d", "--", args.branch)
    if code != 0:
        payload["message"] = err.strip()
        emit(args.json, payload, f"worktree removed; branch {args.branch} stands: {err.strip()}")
        return FINDINGS
    payload.update(ok=True, branchDeleted=True)
    emit(args.json, payload, f"retired {path} and branch {args.branch}")
    return 0


def cmd_worktree(args) -> int:
    if args.action in ("acquire", "release", "slots", "workspace"):
        from quenching.git import slots
        return getattr(slots, args.action)(args)
    if args.action == "add":
        return _add(args)
    if args.action == "adopt":
        return _adopt(args)
    if args.action == "retire":
        return _retire(args)
    repo = _repo_root(os.getcwd())
    if not repo:
        return refuse({"code": "git-worktree-not-repository",
                        "message": "the current directory is not inside a git repository"},
                       args.json)
    results, refusal = _link(repo)
    if refusal:
        return refuse(refusal, args.json)
    emit(args.json, {"ok": True, "paths": results}, "\n".join(_link_lines(results)) or "shared paths: none")
    return 0
