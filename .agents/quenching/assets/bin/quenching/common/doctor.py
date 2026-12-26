"""The top-level environment doctor.

`cq doctor` is the short pre-flight check for a first session.  It owns only prerequisites
shared by more than one front: the Python floor, provider CLI and the documentation runner.
Front-specific health remains with each front's own `doctor` command.

The profile is a conduction scope, not a second dependency declaration.  An absent profile has
the documented meaning "all local fronts are eligible"; a declared profile narrows that set.
The provider is read from the repository remote first, with a valid declared backend used only
when no remote provider is available.  This keeps the check useful before the repository has
completed its provider setup while never making a GitHub repository look like Azure.
"""
from __future__ import annotations

import glob
import importlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable

from quenching.common import access as client_access
from quenching.common import brand as portal_brand
from quenching.common import workspace as workspace_settings
from quenching.common.cache import cache_root
from quenching.common.git import COMMAND_TIMEOUT_S, _git, real_git_path
from quenching.common.config import (active_provider, config_name, config_path,
                                     find_repo_root, layer_warnings, load_config,
                                     prepare_minimal_config, repository_document,
                                     write_minimal_config)
from quenching.common.gitcache import untracked_cache_line, untracked_cache_report
from quenching.common.io import duplicate_keys_message, read_text
from quenching.common.output import OK, emit, refuse


PYTHON_FLOOR = (3, 11)
LOCAL_PROFILES = (
    "knowledge", "design", "components", "ops", "proof", "toolchain", "delivery", "opensource",
)
BACKEND_TO_TOOL = {"github": "gh", "azure-boards": "az"}
TOOL_ORDER = ("gh", "az")


def _version_info() -> tuple[int, int, str]:
    major, minor = sys.version_info[:2]
    return major, minor, f"{major}.{minor}.{sys.version_info[2]}"


def _profile(config: dict) -> dict:
    """Return the effective local profile and preserve whether it was declared."""
    data = config.get("data")
    shared = data.get("shared") if isinstance(data, dict) else None
    declaration = shared.get("profiles") if isinstance(shared, dict) else None
    installed = declaration.get("installed") if isinstance(declaration, dict) else None
    valid = (isinstance(installed, list)
             and all(isinstance(name, str) and name.strip() for name in installed))
    if valid:
        names = [name.strip() for name in installed]
        return {"declared": True, "installed": names, "effective": names, "valid": True}
    # An invalid declaration is not silently used as a partial profile.  The owning front's
    # doctor will name its malformed shape; this pre-flight check retains the safe documented
    # default so a bad profile cannot make a required dependency disappear.
    return {
        "declared": declaration is not None,
        "installed": None,
        "effective": list(LOCAL_PROFILES),
        "valid": declaration is None,
    }


def _backend(config: dict) -> tuple[str | None, str]:
    data = config.get("data")
    declared = data.get("backend") if isinstance(data, dict) else None
    provider = config.get("provider")
    if provider in BACKEND_TO_TOOL:
        return provider, "repository remote"
    if declared in BACKEND_TO_TOOL:
        return declared, "declared backend"
    return None, "not configured"


def required_tools(root: str, config: dict | None = None) -> tuple[str | None, dict, list[dict]]:
    """Resolve the external tools that the selected backend/profile can actually use."""
    config = config or load_config(root)
    backend, _backend_source = _backend(config)
    profile = _profile(config)
    reasons: dict[str, str] = {}
    if backend in BACKEND_TO_TOOL:
        reasons[BACKEND_TO_TOOL[backend]] = f"backend `{backend}`"

    tools = []
    for name in TOOL_ORDER:
        if name in reasons:
            tools.append({"name": name, "reason": reasons[name]})
    return backend, profile, tools


def inspect_environment(root: str, *, which: Callable[[str], str | None] | None = None,
                        config: dict | None = None) -> dict:
    """Collect a side-effect-free environment report."""
    root = os.path.abspath(root)
    # `which` finds `az.cmd` on Windows; the actual spawn resolves that launcher past
    # `cmd.exe` (`common.tools.spawn_argv`), so both agree on whether `az` is available.
    which = which or shutil.which
    major, minor, version = _version_info()
    backend, profile, requirements = required_tools(root, config)
    for item in requirements:
        item["found"] = which(item["name"])
        item["available"] = bool(item["found"])
    missing = [item["name"] for item in requirements if not item["available"]]
    return {
        "root": root,
        "python": {
            "version": version,
            "required": f">={PYTHON_FLOOR[0]}.{PYTHON_FLOOR[1]}",
            "available": (major, minor) >= PYTHON_FLOOR,
        },
        "backend": backend,
        "profile": profile,
        "requirements": requirements,
        "missing": missing,
    }


def _missing_payload(report: dict) -> dict:
    missing = report["missing"]
    names = ", ".join(f"`{name}`" for name in missing)
    first = missing[0]
    return {
        "code": f"cq-{first}-missing",
        "root": report["root"],
        "python": report["python"],
        "backend": report["backend"],
        "profile": report["profile"],
        "requirements": report["requirements"],
        "missing": missing,
        "message": f"required dependency {names} is not on PATH",
        "remedy": f"install {names}, then run this command again before starting work",
    }


def config_report(root: str) -> dict | None:
    """`_repository_report`, plus `warnings` naming a user or local layer that cannot be
    read or repeats a key."""
    report = _repository_report(root)
    warnings = layer_warnings(find_repo_root(root)) if report is not None else []
    return {**report, "warnings": warnings} if warnings else report


def _repository_report(root: str) -> dict | None:
    """`{present, missing}` for the seeded keys, or `None` where this module ships no seed.

    Reports only: a missing key is information, never a failed prerequisite.
    """
    # By name, not by statement: only the modules that ship the `config` package can seed, and
    # the others must report nothing instead of failing the pre-flight check.
    try:
        seed = importlib.import_module("quenching.config.seed")
    except ImportError:
        return None
    missing_keys, read_repository = seed.missing_keys, seed.read_repository
    document = read_repository(root)
    if document is None:
        provider, refusal = active_provider()
        report = {"present": False, "missing": []}
        if refusal:
            report["refusal"] = refusal["message"]
        elif provider.name != "file":
            report["provider"] = provider.name
        return report
    report = {"present": True, "missing": missing_keys(document, root)}
    duplicates = repository_document(root)[1].get("duplicateKeys")
    if duplicates:
        report["duplicateKeys"] = duplicates
    return report


def _config_line(config: dict | None, path: str | None = None) -> str | None:
    if config is None:
        return None
    lines = [_repository_line(config, path),
             *(f"config: {warning}" for warning in config.get("warnings", []))]
    return "\n  ".join(lines)


def _repository_line(config: dict, path: str | None) -> str:
    if config.get("refusal"):
        return f"config: {config['refusal']}"
    if not config["present"] and config.get("provider") not in (None, "file"):
        return f"config: served by the `{config['provider']}` provider — no document returned"
    if not config["present"]:
        name = config_name(path)
        if path and os.path.isfile(path):
            return f"config: {name} is not a JSON object — fix the file by hand"
        return f"config: no {name} — `cq config init --write` seeds it"
    if config.get("duplicateKeys"):
        return (f"config: {duplicate_keys_message(config_name(path), config['duplicateKeys'])}"
                " — join them")
    if config["missing"]:
        return (f"config: {len(config['missing'])} seeded key(s) missing "
                f"({', '.join(config['missing'][:3])}{', …' if len(config['missing']) > 3 else ''})"
                " — `cq config check` lists them")
    return "config: every seeded key is declared"


def _run_setup(as_json: bool, root: str, write: bool) -> int:
    result, error = (write_minimal_config(root) if write else prepare_minimal_config(root))
    if error:
        return refuse(error, as_json, [])
    assert result is not None
    action = "written" if write else "preview"
    human = (f"cq doctor setup — {result['path']}\n"
             f"  backend: {result['backend']}\n"
             f"  profile: {', '.join(result['profile']) or '(none)'}\n"
             f"  {action}: {'yes' if write else 'no — rerun with `--setup --write` to confirm'}")
    payload = {"ok": True, "action": f"setup-{action}", **result}
    emit(as_json, payload, human)
    return OK


ANTIVIRUS_CAVEAT = (
    "Nothing here is applied: excluding a path from the antivirus is a security decision for "
    "you or your IT. Under Tamper Protection or a managed policy (Intune, Trend Micro Apex One) "
    "the change is refused locally; hand the plain list to whoever owns the central console.")
UV_TIMEOUT_S = 10


def _owns(candidate: str, common: str) -> bool:
    """`candidate` is a checkout of `common`: its `.git` is that git dir, or a `gitdir:` file to it."""
    dot_git = os.path.join(candidate, ".git")
    if os.path.isfile(dot_git):
        head = read_text(dot_git).strip()
        if not head.startswith("gitdir:"):
            return False
        target = os.path.join(candidate, head[len("gitdir:"):].strip())
        return _canonical(target) == _canonical(common)
    if not os.path.isdir(dot_git) or _canonical(dot_git) != _canonical(common):
        return False
    # A bare `.git` parent (`--separate-git-dir`) carries the git dir but none of its files: a
    # checkout is proven by one tracked file the index recorded there (its inode, size and mtime,
    # so uncommitted edits elsewhere do not matter), or by every tracked file carrying the index's
    # content (a clean checkout whose stat is stale). `diff` refreshes the index it reads, so
    # both read a throwaway copy and the real index is never written.
    index = os.path.join(common, "index")
    if not os.path.isfile(index):
        return False
    try:
        with tempfile.TemporaryDirectory() as scratch:
            env = {**os.environ, "GIT_INDEX_FILE": shutil.copyfile(
                index, os.path.join(scratch, "index"))}
            listed = subprocess.run(["git", "--git-dir", common, "ls-files", "-z", "--debug"],
                                    capture_output=True, cwd=candidate, timeout=COMMAND_TIMEOUT_S,
                                    env=env)
            if listed.returncode != 0 or not listed.stdout:
                return False
            if _stat_matches(candidate, listed.stdout):
                return True
            argv = ["git", "--git-dir", common, "--work-tree", candidate, "diff", "--quiet",
                    "--no-ext-diff", "--no-textconv", "--ignore-submodules"]
            return subprocess.run(argv, capture_output=True, cwd=candidate,
                                  timeout=COMMAND_TIMEOUT_S, env=env).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


_INDEX_ENTRY = re.compile(
    rb"(?:\A|\n)([^\0\n]+)\0  ctime: [^\n]*\n  mtime: (\d+):(\d+)\n  dev: \d+\tino: (\d+)\n"
    rb"  uid: [^\n]*\n  size: (\d+)\t")


def _stat_matches(candidate: str, listing: bytes) -> bool:
    """One entry of `ls-files -z --debug` is the file in `candidate`: same inode, size and mtime.

    An inode of 0 (not recorded, as on Git for Windows) proves nothing: a same-named copy could
    match size and mtime."""
    mask = 0xFFFFFFFF
    for match in _INDEX_ENTRY.finditer(listing):
        rel, sec, nsec, ino, size = match.groups()
        if not int(ino):
            continue
        try:
            st = os.lstat(os.path.join(candidate, os.fsdecode(rel)))
        except OSError:
            continue
        if ((st.st_ino & mask) == int(ino) and (st.st_size & mask) == int(size)
                and (st.st_mtime_ns // 10**9) & mask == int(sec)
                and (not int(nsec) or st.st_mtime_ns % 10**9 == int(nsec))):
            return True
    return False


def _primary_root(root: str) -> tuple[str | None, bool]:
    """The primary worktree, proven: never the parent of a git dir only by its name.

    In the primary worktree it is the toplevel; in a slot it is the first candidate that owns the
    shared git dir — the sibling without `-slot-<n>`, then the parent of a `.git` common dir —
    else the slot's own toplevel, narrower and never broader, with `False` beside it: the
    fallback is no primary. `(None, False)` outside a git repository: the raw root is never
    offered as the repository."""
    top = _git(root, "rev-parse", "--show-toplevel").strip()
    if not top:
        return None, False
    top = os.path.normpath(top)
    common = _git(root, "rev-parse", "--git-common-dir").strip()
    common = real_git_path(root, common) if common else ""
    git_dir = _git(root, "rev-parse", "--absolute-git-dir").strip()
    if not common or _canonical(git_dir) == _canonical(common):
        return top, True
    candidates = []
    stem = re.sub(r"-slot-\d+$", "", os.path.basename(top))
    if stem != os.path.basename(top):
        candidates.append(os.path.join(os.path.dirname(top), stem))
    if os.path.basename(common) == ".git":
        candidates.append(os.path.dirname(common))
    for candidate in candidates:
        if _owns(candidate, common):
            return os.path.normpath(candidate), True
    return top, False


def _canonical(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def _too_broad(path: str) -> bool:
    """A disk root, the home or an ancestor of it, or the system temp or an ancestor of it."""
    target = _canonical(path)
    if os.path.dirname(target) == target:
        return True
    for anchor in (os.path.expanduser("~"), tempfile.gettempdir()):
        anchor = _canonical(anchor)
        if target == anchor or anchor.startswith(target.rstrip(os.sep) + os.sep):
            return True
    return False


def _uv_cache_dir(which: Callable[[str], str | None]) -> str | None:
    uv = which("uv")
    if not uv:
        return None
    try:
        out = subprocess.run([uv, "cache", "dir"], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=UV_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return None
    path = out.stdout.strip()
    return path if out.returncode == 0 and path else None


def antivirus_report(root: str, *, which: Callable[[str], str | None] | None = None) -> dict:
    """The paths and processes an on-access scanner should spare for this repository.

    Read-only: it resolves paths and runs `uv cache dir` when `uv` is on PATH, nothing else."""
    which = which or shutil.which
    primary, proven = _primary_root(os.path.abspath(root))
    if primary is None:
        return {"refusal": {
            "code": "cq-antivirus-no-repo",
            "root": os.path.abspath(root),
            "message": f"not inside a git repository: {os.path.abspath(root)}",
            "remedy": "run `cq doctor --antivirus` inside the repository (rode dentro do repositório)",
        }}
    if _too_broad(primary):
        return {"refusal": {
            "code": "cq-antivirus-unsafe-root",
            "root": primary,
            "message": f"the repository root is too broad to exclude: {primary} is a disk root, "
                       "the home, the system temp or an ancestor of one",
            "remedy": "keep the repository in a folder of its own, then run `cq doctor --antivirus` there",
        }}
    if proven:
        parent, name = os.path.split(primary)
        paths = [{"path": primary, "what": "repository (its .git holds the spec store)"}]
        # The slots inside the primary are already covered by its own exclusion.
        pattern = os.path.join(parent, f"{name}-slot-*")
        paths.append({"path": pattern, "what": "worktree slots (wildcard)"})
        paths += [{"path": slot, "what": "worktree slot"}
                  for slot in sorted(glob.glob(pattern)) if os.path.isdir(slot)]
    else:
        paths = [{"path": primary, "what": "worktree (its primary worktree could not be proven)"}]
    paths.append({"path": cache_root(), "what": "quenching cache"})
    venv = os.path.join(primary, ".venv")
    if os.path.isdir(venv):
        paths.append({"path": venv, "what": "virtual environment"})
    uv_cache = _uv_cache_dir(which)
    if uv_cache:
        paths.append({"path": uv_cache, "what": "uv cache"})
    processes = [{"path": os.path.abspath(sys.executable), "what": "python"}]
    git = which("git")
    if git:
        processes.append({"path": os.path.abspath(git), "what": "git"})
    informational = [{
        "path": tempfile.gettempdir(),
        "what": "system temp — not printed as an exclusion: a common malware drop location"}]
    informational += [{"path": p["path"], "what": f"{p['what']} — too broad to exclude"}
                      for p in paths if _too_broad(p["path"])]
    common = _git(primary, "rev-parse", "--git-common-dir").strip()
    common = real_git_path(primary, common) if common else ""
    if common and not _canonical(common).startswith(_canonical(primary).rstrip(os.sep) + os.sep):
        informational.append({"path": common, "what": "git dir outside the worktree — not listed: "
                                                      "its folder is not the repository"})
    return {
        "root": primary,
        "paths": [p for p in paths if not _too_broad(p["path"])],
        "processes": processes,
        "informational": informational,
        "caveat": ANTIVIRUS_CAVEAT,
    }


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _antivirus_human(report: dict) -> str:
    lines = [f"cq doctor --antivirus — {report['root']}", "",
             "Microsoft Defender (an elevated PowerShell):"]
    lines += [f"  Add-MpPreference -ExclusionPath {_ps_quote(p['path'])}" for p in report["paths"]]
    lines += [f"  Add-MpPreference -ExclusionProcess {_ps_quote(p['path'])}"
              for p in report["processes"]]
    lines += ["", "Plain list (a central console such as Trend Micro):"]
    lines += [f"  path     {p['path']}  ({p['what']})" for p in report["paths"]]
    lines += [f"  process  {p['path']}  ({p['what']})" for p in report["processes"]]
    lines += ["", "Not listed:"]
    lines += [f"  {p['path']}  ({p['what']})" for p in report["informational"]]
    lines += ["", report["caveat"]]
    return "\n".join(lines)


def run_antivirus(as_json: bool, root: str) -> int:
    report = antivirus_report(root)
    if "refusal" in report:
        return refuse(report["refusal"], as_json)
    emit(as_json, {"ok": True, **report}, _antivirus_human(report))
    return OK


def run_access(as_json: bool, root: str) -> int:
    """`cq doctor --access`: what each client declares for the slots and the sibling stores.

    Read-only and never a refusal: an absent file, a stale pattern or a missing key is a fact the
    report names, not an error that stops the run."""
    report = client_access.report(root)
    emit(as_json, {"ok": True, **report}, client_access.human(report))
    return OK


def _workspace_line(report: dict) -> str:
    """One line for the standard report: what the file carries, or the gap that matters."""
    path = report["path"]
    if report["state"] == "unreadable":
        return f"workspace: {path} could not be read as JSONC — `cq doctor --workspace` prints the block"
    if report["state"] == "absent":
        if report["declared"]:
            return (f"workspace: {path} is absent — `cq deploy --write` seeds it "
                    "(shared.workspace.vscode)")
        return (f"workspace: {path} is absent — `cq doctor --workspace` prints the block; "
                "declare `shared.workspace.vscode` to let `cq deploy` seed it")
    if report["complete"]:
        return (f"workspace: {path} — {len(report['keys'])}/{len(report['keys'])} "
                "recommended key(s) present")
    gaps: list[str] = []
    if "files.exclude" in report["missing"]:
        gaps.append("files.exclude")
    else:
        gaps += report["missingExclusions"]
    ceiling = report["maxRequests"]
    if "chat.agent.maxRequests" in report["missing"] or ceiling is None \
            or ceiling < workspace_settings.MAX_REQUESTS:
        gaps.append(f"chat.agent.maxRequests >= {workspace_settings.MAX_REQUESTS}")
    return (f"workspace: {path} — gap(s): {', '.join(gaps)} — `cq doctor --workspace` "
            "prints the block")


def _tasks_line(report: dict) -> str:
    """One line for the standard report: what `.vscode/tasks.json` carries, or the gap."""
    path = report["path"]
    if report["state"] == "unreadable":
        return f"tasks: {path} could not be read as JSONC — `cq doctor --workspace` prints the tasks"
    if report["state"] == "absent":
        if report["declared"]:
            return (f"tasks: {path} is absent — `cq deploy --write` seeds it "
                    "(shared.workspace.vscode)")
        return (f"tasks: {path} is absent — `cq doctor --workspace` prints the tasks; "
                "declare `shared.workspace.vscode` to let `cq deploy` seed it")
    if report["complete"]:
        return f"tasks: {path} — {len(report['labels'])} task(s) present"
    return (f"tasks: {path} — missing: {', '.join(report['missing'])} — "
            "`cq doctor --workspace` prints them")


def _workspace_human(root: str, report: dict, tasks: dict) -> str:
    lines = [f"cq doctor --workspace — {os.path.abspath(root)}",
             f"  .vscode/settings.json: {report['state']}"
             + (f" — {report['reason']}" if report.get("reason") else ""),
             f"  .vscode/tasks.json: {tasks['state']}"
             + (f" — {tasks['reason']}" if tasks.get("reason") else ""),
             f"  shared.workspace.vscode: "
             f"{'declared' if report['declared'] else 'not declared'}"]
    if report["state"] == "present":
        lines.append(f"  files.exclude: {len(report['excluded'])}/{len(workspace_settings.EXCLUDED)}"
                     " path(s) excluded")
        ceiling = report["maxRequests"]
        lines.append(f"  chat.agent.maxRequests: "
                     f"{ceiling if ceiling is not None else 'absent'} "
                     f"(recommended {workspace_settings.MAX_REQUESTS})")
    lines += ["", "The block to write (this prints; nothing is applied):",
              workspace_settings.snippet().rstrip("\n"),
              "",
              "The tasks to write (this prints; nothing is applied):",
              workspace_settings.tasks_snippet().rstrip("\n"),
              "",
              "The live half is not proved here: open the workspace in VS Code (Copilot) and",
              "search a term that only exists under .agents/quenching; a result outside the",
              "block means the client ignored the key in this workspace. Run one task and check",
              "that no model turn was spent."]
    return "\n".join(lines)


def run_workspace(as_json: bool, root: str) -> int:
    """Report the recommended workspace settings and what the file carries; write nothing."""
    report = workspace_settings.report(root)
    tasks = workspace_settings.tasks_report(root)
    emit(as_json, {"ok": True, "root": os.path.abspath(root), "workspace": report,
                   "tasks": tasks, "snippet": workspace_settings.snippet(),
                   "tasksSnippet": workspace_settings.tasks_snippet()},
         _workspace_human(root, report, tasks))
    return OK


def run(as_json: bool, root: str, *, setup: bool = False, write: bool = False,
        antivirus: bool = False, access: bool = False,
        workspace: bool = False) -> int:
    """Render the top-level doctor and preserve the CQ refusal door for missing prerequisites."""
    resolved_root = os.path.abspath(root)
    if not os.path.isdir(resolved_root):
        return refuse({
            "code": "cq-root-missing",
            "root": resolved_root,
            "message": f"target root does not exist: {resolved_root}",
            "remedy": "pass `--root` a directory that contains the target repository",
        }, as_json, [])
    if setup:
        return _run_setup(as_json, resolved_root, write)
    if antivirus:
        if write:
            return refuse({
                "code": "cq-setup-write-without-setup",
                "message": "`--write` is valid only with `--setup`; `--antivirus` writes nothing",
                "remedy": "run the same command without `--write` and apply what it prints yourself",
            }, as_json, [])
        return run_antivirus(as_json, resolved_root)
    if access:
        if write:
            return refuse({
                "code": "cq-setup-write-without-setup",
                "message": "`--write` is valid only with `--setup`; `--access` writes nothing",
                "remedy": "run the same command without `--write` and paste the block it prints yourself",
            }, as_json, [])
        return run_access(as_json, resolved_root)
    if workspace:
        if write:
            return refuse({
                "code": "cq-setup-write-without-setup",
                "message": "`--write` is valid only with `--setup`; `--workspace` writes nothing",
                "remedy": "run the same command without `--write` and apply what it prints yourself",
            }, as_json, [])
        return run_workspace(as_json, resolved_root)
    if write:
        return refuse({
            "code": "cq-setup-write-without-setup",
            "message": "`--write` is valid only with `--setup`",
            "remedy": "add `--setup` to this command when you intend to create the config",
        }, as_json, [])
    report = inspect_environment(resolved_root)
    if not report["python"]["available"]:
        return refuse({
            "code": "cq-python-floor",
            "root": report["root"],
            "python": report["python"],
            "message": (f"Python {PYTHON_FLOOR[0]}.{PYTHON_FLOOR[1]} or newer is required; "
                         f"found {report['python']['version']}"),
            "remedy": "install or select a supported Python runtime before starting work",
        }, as_json, [])
    if report["missing"]:
        return refuse(_missing_payload(report), as_json, [])

    tools = ", ".join(f"{item['name']} ({item['found']})" for item in report["requirements"])
    profile = report["profile"]
    profile_text = ", ".join(profile["effective"]) or "(none)"
    human = (f"cq doctor — {report['root']}\n"
             f"  Python: {report['python']['version']} (requires {report['python']['required']})\n"
             f"  backend: {report['backend'] or '(none)'}\n"
             f"  profile: {profile_text}\n"
             f"  dependencies: {tools or '(none required)'}")
    config = config_report(resolved_root)
    if config is not None:
        report = {**report, "config": config}
        human += f"\n  {_config_line(config, config_path(find_repo_root(resolved_root)))}"
    workspace_report = workspace_settings.report(resolved_root)
    tasks_report = workspace_settings.tasks_report(resolved_root)
    if (workspace_report["state"] != "absent" or workspace_report["declared"]
            or tasks_report["state"] != "absent"
            or os.path.isdir(os.path.join(resolved_root, ".vscode"))):
        report = {**report, "workspace": workspace_report, "tasks": tasks_report}
        human += f"\n  {_workspace_line(workspace_report)}"
        human += f"\n  {_tasks_line(tasks_report)}"
    brand = portal_brand.read(find_repo_root(resolved_root))
    if brand.declared:
        report = {**report, "portalBrand": {"ok": not brand.problems, "problems": brand.problems}}
        human += f"\n  {portal_brand.line(brand)}"
    git_cache = untracked_cache_report(resolved_root)
    if git_cache is not None:
        report = {**report, "gitCache": git_cache}
        line = untracked_cache_line(git_cache)
        human += f"\n  {line}" if line else ""
    client = client_access.report(resolved_root)
    report = {**report, "access": client}
    human += f"\n  {client_access.summary(client)}"
    # Imported here: `cq specs status` imports this module and stays inside its import budget.
    from quenching.common.opencode_guard import guard_line, guard_report
    guard = guard_report(resolved_root)
    if guard is not None:
        report = {**report, "opencodeGuard": guard}
        human += f"\n  {guard_line(guard)}"
    from quenching.common import governance
    inert = governance.report(resolved_root)
    report = {**report, "governance": inert}
    for line in governance.lines(inert):
        human += f"\n  {line}"
    git_slots = importlib.import_module("quenching.git.slots")  # at run time: no static edge
    try:
        inert_slots = git_slots.inert_locks(resolved_root)
    except Exception:  # a doctor never fails on a repository `git` cannot list
        inert_slots = []
    if inert_slots:
        report = {**report, "slotLocks": {"inert": inert_slots, "message": git_slots.INERT}}
        for item in inert_slots:
            human += (f"\n  WARNING slot {item['path']} (spec {item['spec']}) is locked with no "
                      "session: the primary-checkout protection is inert for it")
    moved_slots = importlib.import_module("quenching.common.moved_slots")
    try:
        moved = moved_slots.moved_slots(resolved_root)
    except Exception:  # as above: a doctor never fails on a repository `git` cannot list
        moved = None
    if moved:
        report = {**report, "movedSlots": moved}
        human += f"\n  WARNING {moved['message']}"
    from quenching.common import surface_version
    surface = surface_version.report(resolved_root)
    if surface is not None:
        report = {**report, "surfaceVersion": surface}
        human += f"\n  {surface_version.line(surface)}"
    emit(as_json, {"ok": not inert["findings"], **report}, human)
    return 1 if inert["findings"] else OK
