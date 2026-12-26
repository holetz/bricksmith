"""`cq deploy` — plan, check or write the quenching surface in a target repository."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath

from quenching.common import access
from quenching.common.git import real_git_path
from quenching.common.links import (_git_folders, _in_git_dir, _is_link, _linked_part, _outside,
                                    _safe_relative)
from quenching.common.deploy import (COMPILED, DEPLOYING, MANIFEST, drop_bytecode, dumps_hash_manifest,
                                     is_bytecode, read_manifest)
from quenching.common.modules import hook_rules_refusal
from quenching.common.opencode_guard import deploy_warning, guard_report
from quenching.common import workspace as workspace_settings
from quenching.common.config import config_name_for, repository_document
from quenching.common.io import duplicate_keys_message
from quenching.common.output import FINDINGS, OK, REFUSAL, NoAbbrevParser, emit, printable, refuse, shell_line
from quenching.common.version import VERSION
from quenching.components.commands import bridge as bridge_cmd
from quenching.components.commands import migrate as migrate_cmd
from quenching.deploy import bootstrap as deploy_bootstrap
from quenching.deploy import mcpfiles
from quenching.deploy import rules as deploy_rules
from quenching.deploy import settings as claude_settings
from quenching.deploy import tree as deploy_tree
from quenching.deploy.keep import keep_json, keep_lines

LEGACY = (".claude/commands", ".claude/references", ".agents/.generated-from.json")
GENERATED_ROOTS = (".agents/quenching/", ".agents/skills/quenching-", ".claude/skills/quenching-",
                   ".claude/agents/quenching-")
MCP_MOUNTS = {"all", "specs"}  # `all` is `cq mcp`; `specs` is `cq specs mcp`; a name of
# `quenching.mcp.catalog.MOUNTS` (`core`) or a comma list of pillars reaches the rest
MCP_DEFAULT_MOUNT = "all"
SETTINGS = ".claude/settings.json"
# Owned files another cq tool rewrites on purpose: `cq components bridge` restamps its marker with
# the same generator line and its hashes. They carry no human work, so a difference is never `edited`.
TOOL_REWRITTEN = {deploy_tree.CLAUDE_SKILLS + "/.generated-files.json"}
# The sha256 of what the last deploy wrote in the source repository, whose tracked manifest records
# none. Local and git-ignored, so two branches never conflict on it.
WRITTEN = ".quenching/deploy-written.json"
# `{rel: [sha256]}` a write meant to leave, recorded before its first file and dropped after the
# manifest: what an interrupted write left is the deploy's, not an edit made in the target.
PENDING = ".quenching/deploy-pending.json"
# The suffix of the file `_replace` writes beside its destination; a killed write leaves it behind.
TEMPORARY = ".cq-tmp"
LEFTOVER = re.compile(rf"\.(.+)\.[0-9a-f]{{8}}{re.escape(TEMPORARY)}", re.DOTALL)
HOOKS_PATH = deploy_tree.PAYLOAD + "/assets/githooks"
# The client families a repository may ask the deploy to project. `github` is the `.github/agents`
# tree; 463 and 464 extend the same value with their own artifacts, never a harness branch.
PROJECTIONS = ("github",)
HARNESSES = ("claude", "codex", "opencode")  # the default: every harness


def _mcp_refusal(message: str, **extra) -> dict:
    return {"code": "ct-deploy-mcp", "message": message, **extra,
            "remedy": "declare `shared.mcp` as {mount: \"all\"|\"specs\", command: [<python prefix>], "
                      "cliFallback: true|false} "
                      "to override the default, or remove the key"}


def _projection_refusal(message: str, **extra) -> dict:
    return {"code": "ct-deploy-projection", "message": message, **extra,
            "remedy": f"declare `shared.projections` as a list chosen from "
                      f"{', '.join(PROJECTIONS)}, or remove the key for no client projection"}


def _projections_option(target: Path) -> tuple[list[str], dict | None]:
    """`shared.projections` from the repository layer, validated before anything is written.

    Read through `repository_document`, never the merged envelope: a projection is the
    repository's, and the user layer would make the generated files vary by machine."""
    document, _info, refusal = repository_document(str(target))
    if refusal:
        return [], refusal
    shared = (document or {}).get("shared")
    raw = shared.get("projections") if isinstance(shared, dict) else None
    if raw is None:
        return [], None
    if not isinstance(raw, list) or not all(isinstance(item, str) and item for item in raw):
        return [], _projection_refusal("`shared.projections` must be a list of client names",
                                       projections=raw)
    unknown = [item for item in raw if item not in PROJECTIONS]
    if unknown:
        return [], _projection_refusal(
            f"`shared.projections` names a client this deploy does not project: "
            f"{', '.join(unknown)}", clients=unknown)
    return list(dict.fromkeys(raw)), None


def _worktree_setup(target: Path) -> str | None:
    """`shared.worktreeSetup` from the repository layer: the command the setup workflow runs
    verbatim. Read through `repository_document`, never the merged envelope, for the same reason
    the projections are: a generated file belongs to the repository, not to the machine."""
    document, _info, refusal = repository_document(str(target))
    if refusal:
        return None
    shared = (document or {}).get("shared")
    value = shared.get("worktreeSetup") if isinstance(shared, dict) else None
    return value.strip() if isinstance(value, str) and value.strip() else None


def _opencode_models(target: Path) -> dict[str, str]:
    """`shared.opencodeModels` from the repository layer: source band -> the host's
    `providerID/modelID`. Read through `repository_document`, like the projections; a malformed
    value is ignored here (the deploy then warns the band is unpinned)."""
    document, _info, refusal = repository_document(str(target))
    shared = (document or {}).get("shared") if not refusal else None
    raw = shared.get("opencodeModels") if isinstance(shared, dict) else None
    if not isinstance(raw, dict):
        return {}
    return {band: host.strip() for band, host in raw.items()
            if isinstance(band, str) and isinstance(host, str) and "/" in host.strip()}


DISPATCH_EVENTS = ("PreToolUse", "PostToolUse", "SessionStart", "Stop", "SubagentStop")
DISPATCH_MIN_TIMEOUT = claude_settings.DEADLINE_MARGIN + 1
DISPATCH_DEFAULT_TIMEOUT = 30  # a repository body's timeout when neither it nor the block names one


def _dispatch_refusal(message: str, **extra) -> dict:
    return {"code": "ct-deploy-dispatch", "message": message, **extra,
            "remedy": "declare `shared.dispatch` as {timeout: <seconds ≥ "
                      f"{DISPATCH_MIN_TIMEOUT}>, bodies: [{{path: <relative .py inside the "
                      "repository>, event: " + "|".join(DISPATCH_EVENTS) + ", matcher: <string>, "
                      "timeout?: <seconds>, if?: [<permission rule>] (PreToolUse|PostToolUse)}]}, or remove "
                      "the key"}


def _timeout(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= DISPATCH_MIN_TIMEOUT


def _duplicate_key_warnings(target: Path) -> list[str]:
    """A warning, never a refusal: a target that carried the repetition before this check must
    keep deploying, and the last declaration is read as it always was."""
    _document, info, _refusal = repository_document(str(target))
    keys = info.get("duplicateKeys")
    return [duplicate_keys_message(config_name_for(str(target)), keys)] if keys else []


def _dispatch_option(target: Path) -> tuple[dict | None, list[str], dict | None]:
    """`shared.dispatch` from the repository layer: the PreToolUse timeout and the repository's
    own hook bodies, validated before anything is written; `(value, warnings, refusal)`.

    Read through `repository_document`, never the merged envelope: the generated
    `.claude/settings.json` belongs to the repository, not to the machine. A body whose path
    leaves the repository refuses; a body whose file is missing only warns, and the dispatcher
    skips it."""
    document, _info, refusal = repository_document(str(target))
    if refusal:
        return None, [], refusal
    shared = (document or {}).get("shared")
    raw = shared.get("dispatch") if isinstance(shared, dict) else None
    if raw is None:
        return None, [], None
    if not isinstance(raw, dict):
        return None, [], _dispatch_refusal("`shared.dispatch` must be an object")
    unknown = sorted(set(raw) - {"timeout", "bodies"})
    if unknown:
        return None, [], _dispatch_refusal(
            f"`shared.dispatch` has unknown key(s): {', '.join(unknown)}", keys=unknown)
    timeout = raw.get("timeout")
    if timeout is not None and not _timeout(timeout):
        return None, [], _dispatch_refusal(
            f"`shared.dispatch.timeout` must be an integer ≥ {DISPATCH_MIN_TIMEOUT}",
            timeout=timeout)
    bodies, warnings = [], []
    raw_bodies = raw.get("bodies", [])
    if not isinstance(raw_bodies, list):
        return None, [], _dispatch_refusal("`shared.dispatch.bodies` must be a list")
    for index, body in enumerate(raw_bodies):
        where = f"`shared.dispatch.bodies[{index}]`"
        if not isinstance(body, dict) or set(body) - {"path", "event", "matcher", "timeout", "if"}:
            return None, [], _dispatch_refusal(
                f"{where} must be an object with `path`, `event`, `matcher` and an optional "
                "`timeout` and `if`")
        path, event, matcher = body.get("path"), body.get("event"), body.get("matcher")
        if not isinstance(path, str) or not claude_settings.project_body(path):
            return None, [], _dispatch_refusal(
                f"{where}.path must be a `.py` path relative to the repository root, of letters, "
                "digits, `_`, `.`, `-` and `/`, with no `..` segment", path=path)
        if event not in DISPATCH_EVENTS:
            return None, [], _dispatch_refusal(
                f"{where}.event must be one of {', '.join(DISPATCH_EVENTS)}", event=event)
        if not isinstance(matcher, str) or not matcher:
            return None, [], _dispatch_refusal(f"{where}.matcher must be a non-empty string")
        body_timeout = body.get("timeout", timeout or DISPATCH_DEFAULT_TIMEOUT)
        if not _timeout(body_timeout):
            return None, [], _dispatch_refusal(
                f"{where}.timeout must be an integer ≥ {DISPATCH_MIN_TIMEOUT}",
                timeout=body_timeout)
        rules = {}
        if "if" in body:
            refusal = hook_rules_refusal(body["if"], event)
            if refusal:
                return None, [], _dispatch_refusal(f"{where}: {refusal}", rules=body["if"])
            rules = {"if": list(body["if"])}
        if not (target / path).is_file():
            warnings.append(f"shared.dispatch: {path} is not a file in the repository; the "
                            "dispatcher skips it until it exists")
        bodies.append({"name": path, "event": event, "matcher": matcher,
                       "timeout": body_timeout, **rules})
    return {"timeout": timeout, "bodies": bodies}, warnings, None


def _hooks_delegate_identity(target: Path, hooks_path: str) -> bool:
    """True when the clone's own hooks directory has an executable `pre-commit` and `pre-push`
    whose code (comments ignored) calls `cq git identity` or runs the shipped hook of the same
    name (a textual check; the hooks are never run)."""
    directory = Path(hooks_path)
    if not directory.is_absolute():
        directory = target / directory
    for name in ("pre-commit", "pre-push"):
        hook = directory / name
        try:
            text = hook.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        if os.name != "nt" and not os.access(hook, os.X_OK):
            return False
        code = (re.sub(r"\s#.*", "", line).strip() for line in text.splitlines())
        if not any(line and not line.startswith("#")
                   and ("git identity" in line or f"assets/githooks/{name}" in line)
                   for line in code):
            return False
    return True


def _identity_hooks_warnings(target: Path) -> list[str]:
    """A declared email allowlist with the shipped hooks inactive in this clone. Deploy writes no
    git configuration: activating the hooks stays a per-machine choice."""
    document, _info, _refusal = repository_document(str(target))
    shared = (document or {}).get("shared")
    block = shared.get("gitIdentity") if isinstance(shared, dict) else None
    if not isinstance(block, dict) or "allowedEmails" not in block:
        return []
    done = subprocess.run(["git", "-C", str(target), "config", "--local", "core.hooksPath"],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    current = done.stdout.strip().rstrip("/")
    if done.returncode not in (0, 1) or current == HOOKS_PATH:
        return []
    if current and _hooks_delegate_identity(target, current):
        return []
    if current:
        return [f"shared.gitIdentity.allowedEmails is declared and core.hooksPath is {current}: "
                "call `.agents/quenching/bin/cq git identity --staged` (pre-commit) and "
                "`--pre-push --remote \"$1\"` (pre-push) from those hooks"]
    return ["shared.gitIdentity.allowedEmails is declared but the identity hooks are not active "
            f"in this clone: git config core.hooksPath {HOOKS_PATH} "
            "(or `.agents/quenching/bin/cq git hooks --write`)"]


def _mcp_option(target: Path) -> tuple[dict | None, dict | None]:
    """`shared.mcp` from the repository layer, validated before anything is written.

    Read through `repository_document`, never the merged envelope: `_apply_user_layer` would
    make the generated file vary by machine. Absent is absence, not an error.
    """
    document, _info, refusal = repository_document(str(target))
    if refusal:
        return None, refusal
    shared = (document or {}).get("shared")
    raw = shared.get("mcp") if isinstance(shared, dict) else None
    if raw is None:
        return None, None
    if not isinstance(raw, dict):
        return None, _mcp_refusal("`shared.mcp` must be an object with `mount` and `command`")
    unknown = sorted(set(raw) - {"mount", "command", "cliFallback"})
    if unknown:
        return None, _mcp_refusal(f"`shared.mcp` has unknown key(s): {', '.join(unknown)}",
                                  keys=unknown)
    mount = raw.get("mount", MCP_DEFAULT_MOUNT)
    from quenching.mcp import catalog
    unknown_pillars = catalog.mount_refusal(mount)
    if unknown_pillars:
        return None, _mcp_refusal(
            "`shared.mcp.mount` must be `all`, `specs`, one of the named mounts "
            f"({', '.join(sorted(catalog.MOUNTS))}), or a comma-separated list of pillars; it "
            f"names no pillar this process routes: {', '.join(unknown_pillars)}", mount=mount)
    command = raw.get("command")
    if command is not None and (not isinstance(command, list) or not command
                                or not all(isinstance(part, str) and part for part in command)):
        return None, _mcp_refusal(
            "`shared.mcp.command` must be a non-empty list of strings — the prefix that finds "
            "Python, e.g. [\"uv\", \"run\", \"--no-project\", \"python\"]; the runtime path and "
            "the mount are appended by deploy")
    fallback = raw.get("cliFallback", False)
    if not isinstance(fallback, bool):
        return None, _mcp_refusal("`shared.mcp.cliFallback` must be true or false",
                                  cliFallback=fallback)
    declared = {"mount": mount, "command": list(command) if command is not None else None}
    return {**declared, "cliFallback": True} if fallback else declared, None


def _split(values: list[str] | None) -> list[str]:
    out: list[str] = []
    for value in values or []:
        out.extend(part.strip() for part in value.split(",") if part.strip())
    return out


def _change(change: str, rel: str) -> dict:
    return {"path": rel, "change": change}


def _without_commit(document: dict | None) -> dict | None:
    return {k: v for k, v in document.items() if k != "sourceCommit"} \
        if isinstance(document, dict) else document


def regression(source: Path, previous: dict | None) -> dict | None:
    """The recorded source commit when this source no longer holds it, with what would be lost.

    `None` when the manifest records none, the source is no git checkout, or the recorded commit
    is an ancestor of the source's HEAD. A commit the source does not know is reported with no
    list: the history cannot be compared, so it only warns."""
    recorded_commit = (previous or {}).get("sourceCommit")
    head = deploy_tree.source_commit(source)
    if not isinstance(recorded_commit, str) or not head or recorded_commit == head:
        return None

    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(source), *args], capture_output=True, text=True,
                              encoding="utf-8",
                              timeout=60, check=False)
    try:
        if git("cat-file", "-e", f"{recorded_commit}^{{commit}}").returncode != 0:
            return {"recorded": recorded_commit, "head": head, "known": False, "lost": []}
        if git("merge-base", "--is-ancestor", recorded_commit, head).returncode == 0:
            return None
        lost = git("log", "--format=%h %s", "--max-count=50", f"{head}..{recorded_commit}")
    except (OSError, subprocess.SubprocessError):
        return None
    return {"recorded": recorded_commit, "head": head, "known": True,
            "lost": lost.stdout.strip().splitlines()}


def _owned(previous: dict | None) -> set[str]:
    return set(_recorded_hashes(previous))


def _recorded_hashes(previous: dict | None) -> dict[str, str]:
    """What the last deploy owned whole. The MCP harness files are the user's and merged, so a
    manifest that still lists them (written before the merge) no longer owns them."""
    files = (previous or {}).get("files")
    return {rel: digest for rel, digest in files.items()
            if isinstance(digest, str) and rel not in mcpfiles.FILES} \
        if isinstance(files, dict) else {}


def _bridge_hashes(target: Path) -> dict[str, str]:
    """What `cq components bridge` recorded under `.claude/skills`: files the bridge wrote and
    hashed, never the user's. A deploy that does not (or no longer) publish that projection still
    owns them, so it adopts them, or deletes them, instead of refusing them as unowned."""
    manifest = target / bridge_cmd.MANIFEST
    if not manifest.is_file() or manifest.is_symlink() or not _contained(target, manifest):
        return {}
    try:
        files = json.loads(manifest.read_text(encoding="utf-8")).get("files")
    except (ValueError, AttributeError):
        return {}
    if not isinstance(files, dict):
        return {}
    home = bridge_cmd.DESTINATION.as_posix()
    owned = {f"{home}/{rel}": digest for rel, digest in files.items()
             if isinstance(rel, str) and isinstance(digest, str) and _safe_relative(rel)}
    owned[bridge_cmd.MANIFEST.as_posix()] = hashlib.sha256(manifest.read_bytes()).hexdigest()
    return owned


def _owned_hashes(target: Path, previous: dict | None) -> dict[str, str]:
    """The files this deploy owns: its own manifest's, plus the bridge's (the deploy's wins), plus
    what an interrupted write created before any manifest named it."""
    owned = {**_bridge_hashes(target), **_recorded_hashes(previous)}
    for rel, digests in _interrupted(target).items():
        path = target / rel
        if (rel not in owned and _safe_relative(rel) and _contained(target, path)
                and not path.is_symlink() and _holds(path, digests)):
            owned[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return owned


def _interrupted(target: Path) -> dict[str, set[str]]:
    """`PENDING`: empty when no write was interrupted, or the record cannot be read."""
    record = target / PENDING
    if record.is_symlink() or not _contained(target, record):
        return {}
    try:
        document = json.loads(record.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(document, dict):
        return {}
    return {rel: {digest for digest in digests if isinstance(digest, str)}
            for rel, digests in document.items() if isinstance(digests, list)}


def _holds(path: Path, digests: set[str] | None) -> bool:
    """The file holds one of the hashed contents, a CRLF work-tree copy of it included."""
    if not digests or not path.is_file():
        return False
    data = path.read_bytes()
    return bool(digests & {hashlib.sha256(data).hexdigest(),
                           hashlib.sha256(deploy_tree.eol_canonical(data)).hexdigest()})


def _mcp_recorded(previous: dict | None) -> list[str]:
    """The harness files whose quenching entry the last deploy wrote."""
    listed = (previous or {}).get("mcpFiles")
    if isinstance(listed, list):
        return [rel for rel in listed if rel in mcpfiles.FILES]
    files = (previous or {}).get("files")
    return [rel for rel in mcpfiles.FILES
            if isinstance(files, dict) and rel in files]


def _user_text(path: Path) -> str | None:
    """A user's file as it is on disk, line endings included; `UnicodeDecodeError` when it is not
    UTF-8, because a lossy read would be written back over the user's bytes."""
    return path.read_bytes().decode("utf-8") if path.is_file() else None


def _primary_checkout(target: Path) -> str | None:
    """The primary checkout of the target's repository (a slot resolves to it), else None."""
    try:
        done = subprocess.run(["git", "-C", str(target), "rev-parse", "--git-common-dir"], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    common = done.stdout.strip()
    if done.returncode != 0 or not common:
        return None
    common = real_git_path(str(target), common)
    if os.path.basename(common) != ".git":
        return None
    return os.path.dirname(common)


def _opencode_wanted(target: Path, current: str | None, env: dict,
                     recorded: dict | None = None) -> tuple[dict, list[str]]:
    """The extras `opencode.json` gets, and why the depth was left out: the `cq` shell rules, and
    `experimental.subagent_depth` unless writing a project `experimental` block would hide a
    global key (anomalyco/opencode#60410).

    No `external_directory` pattern is wanted: the slot and store patterns name one machine's
    checkout, so they live in that machine's global config, written by the per-user bootstrap;
    one a past deploy recorded is stripped before this merge and not written again.

    `recorded` (`--check`) hands back the depth the last deploy decided instead of deriving it: it
    names that machine's global config, so another clone of a committed `opencode.json` is not
    drift. The shell rules are the source's on every machine, so one it no longer ships leaves."""
    # No permission key refuses `worktree_create` (OpenCode v2.4.4), so nothing is denied; a
    # recorded deny of an earlier deploy is stripped before this merge and not written again.
    deny: list[str] = []
    if recorded is not None:
        return {"subagentDepth": recorded.get("subagentDepth"), "externalDirectory": [],
                "bash": list(access.OPENCODE_BASH), "denyTools": deny}, []
    warnings: list[str] = []
    depth: int | None = mcpfiles.SUBAGENT_DEPTH
    try:
        project = json.loads(current).get("experimental") if current else None
    except (ValueError, AttributeError):
        project = None
    if not (isinstance(project, dict) and project):
        # A project block already in place hides the global one already; adding the depth to it
        # hides nothing new.
        hidden, unreadable = mcpfiles.hidden_by_depth(current, env)
        if hidden:
            depth = None
            withheld = (f"{mcpfiles.OPENCODE}: experimental.subagent_depth was not written — a "
                        "project `experimental` block replaces the global one "
                        "(anomalyco/opencode#60410), and ")
            for path, held in mcpfiles.low_global_depths(env).items():
                if held is not None:
                    warnings.append(f"{withheld}{path} sets \"subagent_depth\": "
                                    f"{json.dumps(held)}; raise it to {mcpfiles.SUBAGENT_DEPTH} "
                                    "in that global block by hand")
                elif path in hidden:
                    warnings.append(f"{withheld}{path} sets {', '.join(hidden[path])}; add "
                                    f"\"subagent_depth\": {mcpfiles.SUBAGENT_DEPTH} to that "
                                    "global block by hand")
        warnings.extend(f"{path} could not be read as JSONC; experimental.subagent_depth was "
                        "written without checking which global keys it hides"
                        for path in unreadable if depth is not None)
    return {"subagentDepth": depth, "externalDirectory": [],
            "bash": list(access.OPENCODE_BASH), "denyTools": deny}, warnings


def _mcp_merge(target: Path, wanted: dict[str, list[str]], previous: dict | None,
               env: dict | None = None, keep_patterns: bool = False) -> dict:
    """The quenching entry written into (or taken out of) the user's harness files, unwritten.

    `wanted` maps each file to the argv its entry carries; a file the last deploy wrote and that is
    no longer wanted loses only that entry. Nothing is touched that cannot be read safely.
    `opencode.json` also carries the extras of `_opencode_wanted`; what a past deploy recorded
    there (`opencodeConfig`) and this one no longer wants is taken out, and the rest stays where it
    is, because OpenCode applies the last rule that matches.
    `keep_patterns` (`--check`) reuses the recorded depth: it names the deploying machine's
    global config, so another clone of a committed `opencode.json` is not drift. A write does the
    same when the file already carries every recorded value, so it never swaps a checkout's own
    for this machine's. A recorded `external_directory` pattern is never reused: it is stripped.
    """
    files: list[dict] = []
    warnings: list[str] = []
    recorded = (previous or {}).get("opencodeConfig")
    recorded = recorded if isinstance(recorded, dict) else None
    opencode = None
    for rel in sorted({*wanted, *_mcp_recorded(previous)}):
        path = target / rel
        if not (_safe_relative(rel) and _contained(target, path)) or (path.exists() and not path.is_file()):
            warnings.append(f"{rel} is not a regular file inside the target; its MCP entry was not touched")
            continue
        try:
            on_disk = _user_text(path)
        except UnicodeDecodeError:
            warnings.append(f"{rel} is not valid UTF-8; its MCP entry was not touched — save it as "
                            "UTF-8 and rerun the deploy")
            continue
        current = None if on_disk is None else on_disk.replace("\r\n", "\n")
        if rel in wanted and rel == mcpfiles.OPENCODE:
            base = mcpfiles.opencode_strip(current, recorded) if recorded and current else current
            reuse = keep_patterns or mcpfiles.carries(current, recorded)
            extras, why = _opencode_wanted(target, base, os.environ if env is None else env,
                                           recorded=recorded if reuse else None)
            warnings.extend(why)
            gone = mcpfiles.retired(recorded, extras) if recorded else None
            kept = (mcpfiles.opencode_strip(current, gone)
                    if current and gone and any(v not in (None, []) for v in gone.values()) else current)
            new = (None if current is not None and base is None
                   else mcpfiles.merged(rel, kept, wanted[rel], extras))
            # Record only what the deploy writes: a depth or an allow the user already had is
            # theirs, and the removal must not take it out.
            written = mcpfiles.written_extras(kept, extras, recorded)
            if (recorded is None and not keep_patterns and current is not None
                    and mcpfiles.NAME in current and not any(written.values())):
                # A merge dropped the record of an `opencode.json` that already carries this
                # machine's extras: write nothing there, but record them again, so another
                # machine's `--check` reuses them instead of deriving its own.
                written = mcpfiles.written_extras(kept, extras, recorded=extras)
            opencode = written if new is not None and any(
                v not in (None, []) for v in written.values()) else None
            if new is not None:
                warnings.extend(mcpfiles.overridden_warnings(new, extras))
        elif rel in wanted:
            new = mcpfiles.merged(rel, current, wanted[rel])
        elif current is not None and mcpfiles.NAME in current:
            new = mcpfiles.removed(rel, current, recorded if rel == mcpfiles.OPENCODE else None)
        else:
            continue
        if new is None:
            warnings.append(mcpfiles.unmerged_warning(rel, current))
            continue
        if new and on_disk is not None:
            # The merge decided the content; the user's own lines go back as they were written.
            # OpenCode applies the last permission that matches, so there the order is content.
            new = (keep_lines(on_disk, new) if rel == mcpfiles.CODEX
                   else keep_json(on_disk, new, "permission" if rel == mcpfiles.OPENCODE else ""))
        if new != on_disk:
            files.append({"rel": rel, "text": new, "delete": new == ""})
    return {"files": files, "warnings": warnings, "opencode": opencode}


def _edited(target: Path, rel: str, recorded: str | None, deleting: bool = False) -> bool:
    """The owned file no longer holds the bytes the last deploy wrote: someone edited it.

    Without a recorded hash (a manifest older than the field) the edit is unknowable, so the
    answer is no — the file is treated as the last deploy's, exactly as before. So it is for the
    source repository's own manifest, which records `SOURCE_DERIVED` instead of a hash, on the
    update path, where the source is the truth. A file about to be deleted has no source left, so
    there the commit is the record: a change git reports against `HEAD` is an edit to keep, unless
    the bytes are still the ones `WRITTEN` says the last deploy wrote. A symlink put where a file
    was written is never deleted.
    """
    if deleting and (target / rel).is_symlink():
        return True
    if _holds(target / rel, _interrupted(target).get(rel)):
        return False
    if recorded == deploy_tree.SOURCE_DERIVED and deleting and rel not in TOOL_REWRITTEN:
        status = _git_status(target, rel)
        if not status:
            return status is None
        recorded = _written(target).get(rel)
        if recorded is None:
            return True
    if (recorded in (None, deploy_tree.SOURCE_DERIVED) or rel in TOOL_REWRITTEN
            or Path(rel).suffix in COMPILED):
        return False
    data = _without_bridge_marker(rel, (target / rel).read_bytes())
    # The raw hash still matches a manifest a Windows deploy recorded before the tree was canonical.
    return recorded not in {hashlib.sha256(data).hexdigest(),
                            hashlib.sha256(deploy_tree.eol_canonical(data)).hexdigest()}


def _without_bridge_marker(rel: str, data: bytes) -> bytes:
    """`data` of a skill's source `SKILL.md`, without the marker line when that line, where the
    bridge puts it, is all an older version's write through a link added; else `data` as is."""
    parts = PurePosixPath(rel).parts
    if len(parts) != 4 or parts[:2] != (".agents", "skills") or parts[3] != bridge_cmd.SKILL_FILE:
        return data
    marked = deploy_tree.eol_canonical(data)
    plain = marked.replace(f"{bridge_cmd.marker(parts[2])}\n".encode(), b"", 1)
    try:
        again = bridge_cmd.with_marker(plain.decode("utf-8"), parts[2]).encode("utf-8")
    except UnicodeDecodeError:
        return data
    return plain if again == marked else data


def _written(target: Path) -> dict:
    """`{rel: sha256}` of the last write; empty when absent or unreadable."""
    try:
        document = json.loads((target / WRITTEN).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return document if isinstance(document, dict) else {}


def _uncommitted(target: Path, rel: str) -> bool:
    """Git reports the path as differing from `HEAD`, or cannot answer.

    A git that cannot answer (absent, timed out, no repository, unreadable `HEAD`) proves nothing,
    so the file is read as edited and kept: only a clean answer lets it be deleted.
    """
    return _git_status(target, rel) != ""


def _git_status(target: Path, rel: str) -> str | None:
    """The path's porcelain status against `HEAD`, or `None` when git cannot answer."""
    try:
        done = subprocess.run(["git", "-C", str(target), "status", "--porcelain", "--", rel],
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def _tracked_bytecode(target: Path) -> list[str]:
    """A warning when git already versions bytecode under the payload: the generated `.gitignore`
    cannot untrack it, and the deploy never runs `git rm --cached` itself. A git that cannot answer
    proves nothing, so it warns nothing."""
    folder = deploy_tree.PAYLOAD
    try:
        done = subprocess.run(["git", "-C", str(target), "ls-files", "-z", "--", folder],
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=30)
    except (OSError, subprocess.SubprocessError):
        return []
    if done.returncode != 0:
        return []
    tracked = [name for name in done.stdout.split("\0") if name and is_bytecode(Path(name))]
    if not tracked:
        return []
    # Only bytecode: the pathspecs match `.pyc`, `.pyo` and anything under `__pycache__` (what
    # `is_bytecode` counts), never the `.py` sources; single quotes serve bash and PowerShell alike.
    specs = " ".join(f"':(glob){folder}/**/{tail}'" for tail in ("*.pyc", "*.pyo", "__pycache__/**"))
    return [f"git tracks {len(tracked)} bytecode file(s) under {folder}/, which the generated "
            f"{folder}/.gitignore does not untrack; run `git rm -r --cached --ignore-unmatch -- "
            f"{specs}` and commit — it untracks only bytecode, and the deploy never runs it"]


def _same(path: Path, data: bytes) -> bool:
    """The file holds the generated bytes, a CRLF work-tree copy of them included."""
    disk = path.read_bytes()
    return disk == data or deploy_tree.eol_canonical(disk) == data


def _mode_drift(path: Path, mode: int) -> bool:
    """The executable bit differs. Windows derives the bit from the extension, so it carries none."""
    return os.name != "nt" and bool(path.stat().st_mode & 0o111) != bool(mode & 0o111)


def _migrate_command(target: Path) -> str:
    """The migration run by the `cq` of this process: before the first deploy the target has none,
    and nothing says one is on PATH."""
    return shell_line([sys.executable, str(deploy_tree.source_root() / "assets/bin/cq"), "components",
                   "migrate", "--target", str(target), "--write"])


def _legacy_files(target: Path, rel: str) -> list[str]:
    """Every file under `rel`, a symbolic link counted as one, as git lists them."""
    root = target / rel
    if root.is_file() or root.is_symlink():
        return [rel]
    found = []
    for folder, names, files in os.walk(root):
        links = [name for name in names if (Path(folder) / name).is_symlink()]
        found += [(Path(folder) / name).relative_to(target).as_posix() for name in files + links]
    return sorted(found)


def _git_listed(target: Path, *argv: str) -> set[str] | None:
    """The paths `git ls-files` prints for the legacy surface, or None outside a checkout."""
    try:
        done = subprocess.run(["git", "-C", str(target), "ls-files", "-z", *argv, "--", *LEGACY],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
    except OSError:
        return None
    return {name for name in done.stdout.split("\0") if name} if done.returncode == 0 else None


def _listed(names) -> str:
    return "".join(f"  - {printable(name)}\n" for name in names)


def _legacy_remedy(target: Path) -> str:
    """What the person does next, one kind of step at a time.

    The migration moves only what git tracks, and leaves `opsx/` and any command file that is no
    `.md` in place: without this, the printed command would answer "conformant" and the deploy
    would refuse again. A file git ignores is never staged for the person: it may hold a secret."""
    again = "then run the same deploy again"
    present = [rel for rel in LEGACY if (target / rel).exists()]
    files = {rel: _legacy_files(target, rel) for rel in present}
    empty = [rel for rel in present if not files[rel]]
    if empty:
        return f"delete each empty folder below, {again}:\n{_listed(empty)}".rstrip("\n")
    commands = LEGACY[0]
    stays = [name for rel in present for name in files[rel]
             if name in LEGACY[:2] or (rel == commands and (
                 not name.endswith(".md") or migrate_cmd.legacy_openspec(name)))]
    if stays:
        return (f"the migration does not move the files below; move each one out of {commands}/ "
                f"(or delete it after review), {again}:\n{_listed(stays)}").rstrip("\n")
    tracked = _git_listed(target)
    if tracked is None:
        return ("the migration moves only what git tracks, and this folder is no git repository; "
                f"create it, {again} for the next step:\n"
                f"  {shell_line(['git', '-C', target, 'init'])}")
    ignored = _git_listed(target, "--others", "--ignored", "--exclude-standard") or set()
    if ignored:
        return ("no command here settles this: git ignores the files below, and the migration moves "
                "only what git tracks. Decide for each one: track it in git yourself, if it holds "
                f"nothing secret, or move it out of .claude/; {again}:\n"
                + _listed(sorted(ignored))).rstrip("\n")
    conflicts = migrate_cmd.conflict_lines(migrate_cmd.build_plan(target).conflicts)
    if conflicts:
        return f"{migrate_cmd.CONFLICT_REMEDY}, {again}:\n{_listed(conflicts)}".rstrip("\n")
    untracked = [name for rel in present for name in files[rel] if name not in tracked]
    # Each file by name, read literally: a folder or a `*` would stage what nobody listed.
    steps = [shell_line(["git", "--literal-pathspecs", "-C", target, "add", "--", *untracked])] \
        if untracked else []
    steps.append(_migrate_command(target))
    return ("move them to .agents/ with the migration"
            + (" (it moves only what git tracks, so the untracked ones are staged first)"
               if untracked else "")
            + ":\n" + "".join(f"  {step}\n" for step in steps) + again)


def _legacy_refusal(target: Path) -> dict | None:
    for rel in LEGACY:
        if (target / rel).exists():
            return {
                "code": "ct-deploy-legacy",
                "path": rel.removeprefix(".agents/").removeprefix(".claude/"),
                "message": f"{target / rel} is the legacy .claude surface; deploy will not mix "
                           "the two layouts",
                "remedy": _legacy_remedy(target),
            }
    return None


def _seed_plan(target: Path, seeds: dict[str, str],
               modules: list[str]) -> tuple[list[dict], list[str]]:
    changes, warnings = [], []
    legacy_config = (target / ".claude/quenching.json").exists()
    for rel in seeds:
        if rel == ".agents/quenching.json" and legacy_config:
            continue
        if not (target / rel).exists():
            changes.append(_change("seed", rel))
    if legacy_config:
        warnings.append("legacy .claude/quenching.json is still read; track it in git, then move it "
                        f"to .agents/quenching.json with: {_migrate_command(target)}")
    if (target / "CLAUDE.md").is_file():
        text = (target / "CLAUDE.md").read_text(encoding="utf-8").strip()
        if text == "@AGENTS.md":
            warnings.append("legacy pointer-only CLAUDE.md is present; rerun with --prune-legacy")
        else:
            warnings.append("CLAUDE.md carries its own instructions and shadows AGENTS.md; "
                            + ("consolidate it with `/quenching-align components`"
                               if "quenching-components" in modules
                               else "move them into AGENTS.md by hand") + ", then remove it")
    return changes, warnings


def recorded(previous: dict | None, key: str, allowed: set[str] | None = None):
    """One recorded selection, or None when absent or malformed.

    The manifest makes `cq deploy --write` an upgrade instead of a fresh `core` install: on a
    target that deployed `--modules all`, the defaults would otherwise build a core tree and
    delete every other module's owned file. An explicit flag still wins; this is only the default.
    """
    value = (previous or {}).get(key)
    if allowed is not None:
        return value if value in allowed else None
    if isinstance(value, list) and all(isinstance(item, str) and item for item in value):
        return list(value)
    return None


def _workspace_suggestions(target: Path, declared: bool) -> list[str]:
    """Advice for the two `.vscode` seeds, which the deploy seeds and never rewrites.

    The seed change covers a declared key with no file; this covers a file someone edited and a
    VS Code workspace that never declared the key. Both are advice, never a drift failure.
    """
    report = workspace_settings.report(str(target), declared_value=declared)
    tasks = workspace_settings.tasks_report(str(target))
    if report["state"] == "unreadable":
        return [f"`.vscode/settings.json` could not be read as JSONC ({report['reason']}); the "
                "deploy left it untouched — `cq doctor --workspace` prints the recommended block"]
    if tasks["state"] == "unreadable":
        return [f"`.vscode/tasks.json` could not be read as JSONC ({tasks['reason']}); the "
                "deploy left it untouched — `cq doctor --workspace` prints the recommended tasks"]
    if declared:
        out = []
        if report["state"] == "present" and not report["complete"]:
            gaps = list(report["missingExclusions"]) + list(report["missing"])
            if (report["maxRequests"] or 0) < workspace_settings.MAX_REQUESTS:
                gaps.append(f"chat.agent.maxRequests >= {workspace_settings.MAX_REQUESTS}")
            out.append(f"`.vscode/settings.json` lacks the recommended setting(s) "
                       f"({', '.join(dict.fromkeys(gaps))}); `cq doctor --workspace` prints them "
                       "— the deploy never rewrites the file")
        if tasks["state"] == "present" and not tasks["complete"]:
            out.append(f"`.vscode/tasks.json` lacks the recommended task(s) "
                       f"({', '.join(tasks['missing'])}); `cq doctor --workspace` prints them — "
                       "the deploy never rewrites the file")
        return out
    if (target / ".vscode").is_dir():
        return ["this is a VS Code workspace and `shared.workspace.vscode` is not declared: "
                "declare it to seed `.vscode/settings.json` and `.vscode/tasks.json` "
                "(`cq doctor --workspace` prints both)"]
    return []


def plan(target: Path, built: dict, previous: dict | None,
         workspace: bool = False) -> dict:
    tree, seeds = built["tree"], built["seeds"]
    hashes = _owned_hashes(target, previous)
    owned = set(hashes)
    mirrored = set(built.get("mirrored", ()))
    changes: list[dict] = []
    conflicts = _escaping(target, {*tree, MANIFEST, *_present(target, owned)})
    escaping = {conflict["path"] for conflict in conflicts}
    for rel, (data, _mode_) in sorted(tree.items()):
        path = target / rel
        if rel in escaping:
            continue
        if not path.exists():
            changes.append(_change("create", rel))
        elif not path.is_file():
            conflicts.append({"path": rel, "why": "a directory occupies a generated file's path"})
        elif rel not in owned:
            if not _same(path, data) and rel in mirrored:
                # A tracked mirror of a module outside the selection, no manifest owned it yet:
                # the source is the truth, so it is refreshed, never refused.
                changes.append(_change("update", rel))
            elif not _same(path, data):
                conflicts.append({"path": rel, "why": "exists but no deploy manifest owns it"})
            elif _mode_drift(path, _mode_):
                changes.append(_change("mode", rel))
            else:
                # Already the generated bytes (a bridge written between deploys): claim it.
                changes.append(_change("adopt", rel))
        elif not _same(path, data):
            # Three-way: the bytes on disk, the bytes the last deploy recorded, the new bytes. A
            # file still holding the recorded bytes is an upstream change; anything else is an
            # edit made in the target, which a write would silently discard.
            changes.append(_change("edited" if _edited(target, rel, hashes.get(rel)) else "update", rel))
        elif _mode_drift(path, _mode_):
            # The executable bit is the only part of the mode git carries and a caller can
            # observe; a checkout under umask 0002 creates every file 0o664, which is not drift.
            changes.append(_change("mode", rel))
    for rel in sorted(owned - set(tree) - escaping):
        if (target / rel).is_file():
            changes.append(_change("edited" if _edited(target, rel, hashes.get(rel), deleting=True)
                                   else "delete", rel))
    # A file no manifest owns inside a folder this deploy writes whole (a merge that took another
    # branch's manifest leaves one behind): the commit is the record, as on the owned delete path.
    written = set(tree) | owned | set(_interrupted(target))
    for rel in _strays(target, built, owned):
        changes.append(_change("edited" if not _leftover(target, rel, written)
                               and _uncommitted(target, rel) else "delete", rel))
    # The generated per-user bootstraps live in `.quenching/`, which git ignores: a clone that lacks
    # them is not drift (the CI checkout never has them), and a present copy that differs is stale but
    # local and regenerable: a warning, never a change, so a release leaves the gate green.
    stale_bootstrap = []
    for rel, (data, _mode_) in sorted((built.get("bootstrap") or {}).items()):
        path = target / rel
        link = _linked_part(str(target), rel)
        if link:
            conflicts.append({"path": rel, "why": f"{link} is a symlink; nothing is written "
                                                  "through it"})
        elif _contained(target, path) and path.is_file() and not _same(path, data):
            stale_bootstrap.append(f"{rel} is older than this deploy (a local, git-ignored copy); "
                                   "`cq deploy --write` refreshes it")
    seed_changes, warnings = _seed_plan(target, seeds, built["manifest"]["modules"])
    warnings = [*warnings, *stale_bootstrap, *_tracked_bytecode(target)]
    changes.extend(seed_changes)
    merged = built.get("merged")
    if merged:
        if merged["changed"]:
            changes.append(_change("settings", SETTINGS))
        warnings = [*warnings, *merged["warnings"]]
    mcp = built.get("mcpMerge")
    if mcp:
        changes.extend(_change("mcp", item["rel"]) for item in mcp["files"])
        warnings = [*warnings, *mcp["warnings"]]
    if (target / MANIFEST).exists():
        try:
            current = json.loads((target / MANIFEST).read_text(encoding="utf-8"))
        except ValueError:
            current = None
        # The source commit moves with every source commit: it is no drift of the target.
        if _without_commit(current) != _without_commit(built["manifest"]):
            changes.append(_change("manifest", MANIFEST))
    else:
        changes.append(_change("create", MANIFEST))
    # The strays and the seeds are only known here; the files the deploy merges keys into are the
    # person's, and may be links to a dotfile.
    late = _escaping(target, {change["path"] for change in changes
                              if change["change"] in ("edited", "delete", "seed")})
    conflicts += [conflict for conflict in late if conflict["path"] not in escaping]
    escaping |= {conflict["path"] for conflict in late}
    changes = [change for change in changes if change["path"] not in escaping]
    return {"changes": changes, "conflicts": conflicts, "warnings": warnings,
            "suggestions": _workspace_suggestions(target, workspace)}


def _settings_merge(target: Path, built: dict, previous: dict | None,
                    keep: bool = False) -> dict | None:
    """Merge quenching's own hooks and access rules into the user's `.claude/settings.json`
    without writing.

    Returns None when there is nothing to do, else `{"text": <new text or None>, "delete": bool,
    "warnings": [...]}`; raises `SettingsRefusal` on a file that cannot be merged safely. With no
    Claude harness the wanted set is empty, so only entries a past deploy wrote leave.

    The permission rules are the `cq` entry point only, the same on every machine: the
    `Read/Edit/Write` rules for the slots and the stores name one machine's checkout, so they live
    in that machine's user settings, written by the per-user bootstrap, and one a past deploy
    recorded here leaves. `keep` is accepted for the caller's symmetry and changes nothing.
    """
    wanted = built.get("settings")
    recorded = (previous or {}).get("claudeSettings")
    recorded = recorded if isinstance(recorded, dict) else None
    if wanted is None and recorded is None:
        return None
    path = target / SETTINGS
    if path.exists() and not path.is_file():
        raise claude_settings.SettingsRefusal("the path is not a regular file")
    try:
        current = _user_text(path)
    except UnicodeDecodeError as exc:
        raise claude_settings.SettingsRefusal(f"not valid UTF-8: {exc}") from exc
    keys = recorded.get("attribution") if recorded else []
    keys = keys if isinstance(keys, list) else []
    rules = recorded.get("permissions") if recorded else []
    rules = rules if isinstance(rules, list) else []
    wanted_rules = list(access.CLAUDE_BASH) if _primary_checkout(target) else []
    merged = claude_settings.merge(current, wanted["hooks"] if wanted else [],
                                   wanted["attribution"] if wanted else None, keys,
                                   mcpjson=bool(wanted and wanted.get("mcpjson")),
                                   mcpjson_recorded=bool(recorded and recorded.get("mcpjson")),
                                   permissions=wanted_rules if wanted is not None else None,
                                   permissions_recorded=rules)
    if current is not None and merged.text is not None:
        merged.text = keep_json(current, merged.text)
    if wanted is not None:
        built["manifest"]["claudeSettings"]["attribution"] = sorted(merged.attribution)
        built["manifest"]["claudeSettings"]["mcpjson"] = merged.mcpjson
        built["manifest"]["claudeSettings"]["permissions"] = sorted(merged.permissions)
    delete = (wanted is None and current is not None and recorded is not None
              and json.loads(merged.text if merged.text is not None else current) == {})
    return {"text": merged.text, "delete": delete, "warnings": merged.warnings,
            "changed": delete or (merged.text is not None and merged.text != current)}


def _contained(target: Path, path: Path) -> bool:
    """The path resolves inside the target: a symlinked directory cannot carry a write out."""
    root = os.path.realpath(target)
    parent = os.path.realpath(path.parent)
    return parent == root or parent.startswith(root + os.sep)


def _present(target: Path, rels: set[str]) -> set[str]:
    """The `rels` with something on disk to delete, a dangling link included."""
    return {rel for rel in rels if os.path.lexists(target / rel)}


def _linked_caches(target: Path, rels: set[str]) -> set[str]:
    caches = {f"{folder}/__pycache__" for folder in
              {rel.rpartition("/")[0] for rel in rels if rel.endswith(".py")}}
    return {rel for rel in caches if _is_link(str(target / rel))}


def _escaping(target: Path, rels: set[str]) -> list[dict]:
    """The conflicts of the generated `rels` that resolve outside the target, `--force` or not. A
    linked `__pycache__` beside a generated `.py` counts: the deploy writes and deletes bytecode."""
    generated = {*rels, *_linked_caches(target, rels)}
    return [{"path": rel, "why": why} for rel in sorted(generated)
            if _safe_relative(rel) and (why := _outside(target, rel))]


def _destinations(target: Path, built: dict, previous: dict | None) -> set[str]:
    """Every path a write of `built` may create, change or delete."""
    owned = set(_owned_hashes(target, previous))
    assets = f"{deploy_tree.PAYLOAD}/assets"
    rels = {*built["tree"], *(built.get("bootstrap") or {}), *_present(target, owned),
            *_strays(target, built, owned), *(built["manifest"].get("mcpFiles") or []),
            *_mcp_recorded(previous), MANIFEST, PENDING, WRITTEN,
            *(rel for rel in built["seeds"] if not (target / rel).exists()),
            # `_precompile` compiles this whole folder and `_sweep_bytecode_only` empties the other.
            assets, f"{assets}/bin/quenching", f"{assets}/bin/{DEPLOYING}",
            *(path.relative_to(target).as_posix() for path in (target / assets).rglob("__pycache__")
              if _is_link(str(path)))}
    if built.get("settings") is not None or (previous or {}).get("claudeSettings"):
        rels.add(SETTINGS)
    return rels


def _link_refusal(target: Path, rels: set[str]) -> dict | None:
    """The refusal of the whole run, `--force` or not, before its first byte: one of `rels` really
    is in git's own folder, where a file can run as a hook, or is the source of its own copy."""
    folders = _git_folders(str(target))

    def in_git(rel: str) -> bool:
        return _in_git_dir(str(target), os.path.realpath(target / rel), folders)
    found: dict[str, str] = {}
    entries = False
    for rel in sorted({*rels, *_linked_caches(target, rels)}):
        if not _safe_relative(rel) or not in_git(rel):
            continue
        parts = rel.split("/")
        way = next(way for way in (".", *("/".join(parts[:n + 1]) for n in range(len(parts))))
                   if in_git(way))
        if _is_link(str(target / way)):
            found[way] = f"a symlink leads it into git's own folder, to {os.path.realpath(target / way)}"
        elif way == ".":
            found[way] = "the target itself is git's own folder, or in it"
        else:
            entries = True
            found[rel] = "a deploy record names a path in git's own folder"
    if found:
        return {"code": "ct-deploy-git-folder",
                "conflicts": [{"path": path, "why": why} for path, why in found.items()],
                "message": "the deploy never touches git's own folder, where a file can run as a "
                           "hook, so nothing was written or deleted: "
                           + "; ".join(f"{path} ({why})" for path, why in found.items()),
                "remedy": ("after review, delete each path named from the record that lists it "
                           f"({MANIFEST}, {bridge_cmd.MANIFEST.as_posix()} or {PENDING}), and remove "
                           "each symlink named" if entries else
                           "point --target at a checkout with git's folder elsewhere" if "." in found else
                           "remove each symlink named (what it points to stays)")
                          + ", then run the same command again"}
    source, home = bridge_cmd.SOURCE.as_posix(), bridge_cmd.DESTINATION.as_posix()
    found = bridge_cmd.shared_with_source(target, {
        rel.removeprefix(home + "/") for rel in rels
        if _safe_relative(rel) and rel.startswith(home + "/")})
    if not found:
        return None
    shared, links = [f"{home}/{name}" for name in found], sorted(set(found.values()))
    return {"code": "ct-deploy-same-file",
            "conflicts": [{"path": path, "why": "a symlink makes the copy and its source the same "
                                                "files"} for path in shared],
            "message": f"a symlink ({', '.join(links)}) makes these copies and their source in "
                       f"{source} the same files, so nothing was written or deleted: "
                       + ", ".join(shared),
            "remedy": f"make {source} hold the real files, remove the symlink {', '.join(links)}, "
                      "then run the same command again"}


def _strays(target: Path, built: dict, owned: set[str]) -> list[str]:
    """The files inside a folder the deploy writes whole that neither the new tree nor the
    previous manifest carries; bytecode is `_sweep_bytecode_only`'s, never a stray."""
    tree = built["tree"]
    found = set()
    for folder in built.get("sweep", ()):
        root = target / folder
        if root.is_symlink() or not root.is_dir() or not _contained(target, root):
            continue
        for path in root.rglob("*"):
            rel = path.relative_to(target).as_posix()
            if (path.is_file() and not is_bytecode(path)
                    and rel not in tree and rel not in owned):
                found.add(rel)
    return sorted(found)


def _leftover(target: Path, rel: str, written: set[str]) -> bool:
    """A temporary `_replace` left behind: its exact name, beside a file this deploy writes."""
    found = LEFTOVER.fullmatch(PurePosixPath(rel).name)
    return (bool(found) and not (target / rel).is_symlink()
            and PurePosixPath(rel).with_name(found[1]).as_posix() in written)


def _unlink_owned(target: Path, rel: str) -> None:
    path = target / rel
    if not (path.is_file() and _safe_relative(rel) and _contained(target, path)):
        return
    path.unlink()
    drop_bytecode(path)
    parent = path.parent
    # A link on the way up is the person's: it stays, and `rmdir` refuses it.
    while (parent != target and not _is_link(str(parent)) and parent.is_dir()
           and not any(parent.iterdir())):
        parent.rmdir()
        parent = parent.parent


def _sweep_bytecode_only(target: Path) -> None:
    """Remove each payload package left holding only `__pycache__`: the bytecode of a module a
    newer payload dropped is owned by no manifest, and Python would still import the directory
    as an empty namespace package."""
    packages = target / ".agents/quenching/assets/bin/quenching"
    if not packages.is_dir() or not _contained(target, packages):
        return
    for package in sorted(packages.iterdir()):
        if package.is_symlink() or not package.is_dir():
            continue
        cache = package / "__pycache__"
        if [entry.name for entry in package.iterdir()] != ["__pycache__"] or cache.is_symlink():
            continue
        if all(entry.is_file() and not entry.is_symlink() for entry in cache.iterdir()):
            shutil.rmtree(package)


def _replace(path: Path, data: bytes, mode: int | None = None) -> None:
    """Swap `data` in at `path` through a temporary file beside it, so a write killed half way
    leaves the old bytes or the new ones, never a cut file.

    A link stays a link: the file it names is replaced. Without `mode` an existing file keeps its
    own and a new one takes the umask's."""
    path = Path(os.path.realpath(path))
    if mode is None and path.is_file():
        mode = stat.S_IMODE(path.stat().st_mode)
    temporary = path.parent / f".{path.name}.{secrets.token_hex(4)}{TEMPORARY}"
    try:
        # Born private when a mode follows: the umask must not expose a private file's bytes first.
        with open(temporary, "xb", opener=lambda name, flags: os.open(
                name, flags, 0o666 if mode is None else 0o600)) as handle:
            handle.write(data)
        if mode is not None:
            os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _record_pending(target: Path, tree: dict) -> None:
    """Add this write's plan to `PENDING`, keeping what an earlier interrupted one meant to leave."""
    record = target / PENDING
    if record.is_symlink() or not _contained(target, record):
        return
    intended = _interrupted(target)
    for rel, (data, _mode_) in tree.items():
        intended.setdefault(rel, set()).add(hashlib.sha256(data).hexdigest())
    record.parent.mkdir(parents=True, exist_ok=True)
    _replace(record, json.dumps({rel: sorted(found) for rel, found in sorted(intended.items())})
             .encode("utf-8"))


def _write_mcp(target: Path, merge: dict | None) -> None:
    for item in (merge or {}).get("files", []):
        path = target / item["rel"]
        if item["delete"]:
            _unlink_owned(target, item["rel"])
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            _replace(path, item["text"].encode("utf-8"))


def _write_bootstrap(target: Path, built: dict, written: list[str] | None = None) -> list[str]:
    """Write each bootstrap file through a temporary file and `os.replace`, never through a link:
    one at the file or above it raises. `written` receives each path as it lands, so a caller that
    catches the error knows what was written."""
    written = [] if written is None else written
    for rel, (data, mode) in sorted((built.get("bootstrap") or {}).items()):
        if not _safe_relative(rel):
            raise ValueError(f"unsafe deploy path: {rel}")
        path = target / rel
        link = _linked_part(str(target), rel)
        if link:
            raise ValueError(f"{rel} is not written: {link} is a symlink")
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.is_file() or not _same(path, data):
            handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
            try:
                with os.fdopen(handle, "wb") as fh:
                    fh.write(data)
                os.chmod(temporary, mode)
                os.replace(temporary, path)
            finally:
                if os.path.lexists(temporary):
                    os.unlink(temporary)
        else:
            os.chmod(path, mode)
        written.append(rel)
    return written


def write(target: Path, built: dict, result: dict, prune_legacy: bool) -> None:
    tree, seeds = built["tree"], built["seeds"]
    previous = read_manifest(str(target)) or {}
    owned = set(_owned_hashes(target, previous))
    _record_pending(target, tree)
    # From the first file touched to the manifest, a running MCP server starts no new code; a
    # write that dies half way leaves the marker for the next one to remove.
    server_bin = f"{deploy_tree.PAYLOAD}/assets/bin"
    marker = target / server_bin / DEPLOYING
    if f"{server_bin}/cq" in tree and _contained(target, marker) and not marker.is_symlink():
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
    for rel in sorted(owned - set(tree)):
        _unlink_owned(target, rel)
    for rel in _strays(target, built, owned):
        if rel != f"{server_bin}/{DEPLOYING}":
            _unlink_owned(target, rel)
    _sweep_bytecode_only(target)
    for rel, (data, mode) in sorted(tree.items()):
        if not _safe_relative(rel):
            raise ValueError(f"unsafe deploy path: {rel}")
        path = target / rel
        if _outside(target, rel):
            raise ValueError(f"deploy path leaves the target through a symlink: {rel}")
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.is_file() or not _same(path, data):
            _replace(path, data, mode)
        else:
            os.chmod(path, mode)
    _write_bootstrap(target, built)
    legacy_config = (target / ".claude/quenching.json").exists()
    for rel, text in seeds.items():
        if rel == ".agents/quenching.json" and legacy_config:
            continue
        path = target / rel
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            _replace(path, text.encode("utf-8"))
    merged = built.get("merged")
    if merged and merged["changed"]:
        path = target / SETTINGS
        if merged["delete"]:
            path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            _replace(path, merged["text"].encode("utf-8"))
    _write_mcp(target, built.get("mcpMerge"))
    if prune_legacy:
        pointer = target / "CLAUDE.md"
        if pointer.is_file() and pointer.read_text(encoding="utf-8").strip() == "@AGENTS.md":
            pointer.unlink()
    (target / MANIFEST).parent.mkdir(parents=True, exist_ok=True)
    # Every text goes out as bytes: the deployed tree is LF on Windows too, and a merged user
    # file goes out with the line endings its text already carries.
    _replace(target / MANIFEST, dumps_hash_manifest(built["manifest"]).encode("utf-8"))
    record = target / WRITTEN
    if (deploy_tree.SOURCE_DERIVED in built["manifest"]["files"].values()
            and _contained(target, record) and not record.is_symlink()):
        record.parent.mkdir(parents=True, exist_ok=True)
        _replace(record, json.dumps({rel: hashlib.sha256(data).hexdigest()
                                     for rel, (data, _mode_) in sorted(tree.items())})
                 .encode("utf-8"))
    _unlink_owned(target, PENDING)
    if _contained(target, marker):
        marker.unlink(missing_ok=True)


def _reopen_warning(changes: list[dict]) -> str | None:
    """What to tell whoever wrote over the code a running MCP server may have loaded."""
    server_bin = f"{deploy_tree.PAYLOAD}/assets/bin/"
    if any(c["path"].startswith(server_bin) and (c["path"].endswith((".py", "/cq")))
           for c in changes):
        return ("the quenching code changed: reopen the agent sessions open on this repository (a "
                "running MCP server answers through the new code, but lists the old tools and "
                "arguments)")
    return None


def _precompile(target: Path, python: list[str]) -> str | None:
    """Write the payload's bytecode once, under the interpreter the hooks and the MCP server run.

    Otherwise every first call of a fresh deploy or slot writes its own `.pyc`, each one a file the
    target's real-time antivirus scans. The `.pyc` tag is the loading interpreter's, so the compile
    runs under that prefix, never this process. The bytecode is a cache: no manifest entry, no
    `--check`, and a failure is a warning, never a refusal of a write that already landed.
    """
    assets = target / deploy_tree.PAYLOAD / "assets"
    if not assets.is_dir():
        return None
    try:
        done = subprocess.run([*python, "-m", "compileall", "-q", str(assets)],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"the payload bytecode was not precompiled with `{shell_line(python)}`: {exc}"
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip().splitlines()
        return (f"the payload bytecode was not precompiled with `{shell_line(python)}` "
                f"(exit {done.returncode}){': ' + detail[-1] if detail else ''}")
    return None


def _human(target: Path, built: dict, result: dict, written: bool) -> str:
    manifest = built["manifest"]
    lines = [f"cq deploy — {target}",
             f"  version: {manifest['version']}  modules: {', '.join(manifest['modules'])}"
             f"  runtime: {manifest['runtime']}  harnesses: {', '.join(manifest['harnesses'])}",
             f"  changes: {len(result['changes'])}  conflicts: {len(result['conflicts'])}"
             + ("  (written)" if written else "")]
    for change in result["changes"]:
        lines.append(f"  {change['change']:<8} {change['path']}")
    for conflict in result["conflicts"]:
        lines.append(f"  conflict: {conflict['path']} — {conflict['why']}")
    for warning in result.get("warnings", []):
        lines.append(f"  warning: {warning}")
    for suggestion in result.get("suggestions", []):
        lines.append(f"  suggestion: {suggestion}")
    return "\n".join(lines)


def _parser() -> argparse.ArgumentParser:
    p = NoAbbrevParser(prog="cq deploy",
                       description="install the quenching surface in a target repository")
    p.add_argument("--target", "--root", dest="target", default=".",
                   help="target repository root (default: current directory)")
    p.add_argument("--modules", action="append", default=None,
                   help="modules to deploy: core, all, or a comma list (default: core)")
    p.add_argument("--profiles", action="append", default=None,
                   help="shared.profiles.installed, comma separated (default: derived)")
    p.add_argument("--harness", action="append", default=None,
                   help="claude, codex, opencode, none (default: every harness, "
                        "claude,codex,opencode)")
    p.add_argument("--runtime", choices=("vendor", "uvx"), default=None,
                   help="vendored runtime (offline) or a pinned uvx shim; defaults to the "
                        "manifest's recorded runtime, then vendor")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true", help="write the plan")
    mode.add_argument("--check", action="store_true", help="exit 1 on drift")
    p.add_argument("--force", action="store_true",
                   help="with --write or --remove: replace or delete files edited in the target")
    p.add_argument("--allow-regress", action="store_true",
                   help="with --write: deploy a source that lacks the commit the target was "
                        "last deployed from")
    p.add_argument("--remove", action="store_true",
                   help="plan removing the whole deployed surface; with --write, remove it")
    p.add_argument("--prune-legacy", action="store_true",
                   help="remove a pointer-only CLAUDE.md (content-bearing files are never touched)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--version", action="version", version=VERSION)
    return p


def _guard_missing(harnesses: list[str], built: dict, previous: dict | None) -> dict | None:
    """A source without the OpenCode plugin would delete the one the target carries, unannounced."""
    prefix = deploy_tree.OPENCODE_PLUGIN + "/"
    if "opencode" not in harnesses or any(rel.startswith(prefix) for rel in built["tree"]) \
            or not any(rel.startswith(prefix) for rel in (previous or {}).get("files") or {}):
        return None
    return {"code": "ct-deploy-guard-missing",
            "message": "the target carries the quenching-guard plugin and this source does not; "
                       "the deploy would remove it, so nothing was written",
            "remedy": "deploy from a complete quenching checkout (`python3 quenching/assets/bin/cq "
                      "deploy`) or a wheel that carries the plugin"}


def _evaluate(args, target: Path, previous: dict | None) -> tuple[dict | None, dict | None]:
    """What `cq deploy` would do for `args`, without writing: `(refusal, None)` or `(None, state)`."""
    unreadable = deploy_rules.config_error(target)
    if unreadable:
        name, why = unreadable
        return {"code": "ct-deploy-config", "path": name,
                "message": f"{target / name}: {why}; nothing was written and the installed rules "
                           "stand",
                "remedy": f"fix {name}, or remove it for the defaults, and run the deploy again"}, None
    # An explicit flag, then what the manifest recorded, then every harness.
    harnesses = (_split(args.harness) or recorded(previous, "harnesses")
                 or list(HARNESSES))
    if "none" in harnesses:
        harnesses = [h for h in harnesses if h != "none"]
    for harness in harnesses:
        if harness not in HARNESSES:
            return {"code": "ct-deploy-harness", "harness": harness,
                           "message": f"unknown harness: {harness}"}, None
    runtime = args.runtime or recorded(previous, "runtime", {"vendor", "uvx"}) or "vendor"
    declared, refusal = _mcp_option(target)
    if refusal:
        return refusal, None
    projections, projection_refusal = _projections_option(target)
    if projection_refusal:
        return projection_refusal, None
    dispatch, dispatch_warnings, dispatch_refusal = _dispatch_option(target)
    if dispatch_refusal:
        return dispatch_refusal, None
    workspace_declared, workspace_error = workspace_settings.declared(str(target))
    if workspace_error:
        return {
            "code": "ct-deploy-workspace",
            "message": workspace_error,
            "remedy": "declare `shared.workspace.vscode` as true or false, or remove the "
                      "`shared.workspace` object",
        }, None
    if declared and runtime != "vendor":
        return _mcp_refusal(
            "`shared.mcp` needs `--runtime vendor`: the generated command points at "
            "`.agents/quenching/assets/bin/cq`, which a uvx runtime does not carry"), None
    recorded_mcp = (previous or {}).get("mcp")
    mcpfiles.forget_probes()
    declared_command = declared.get("command") if declared else None
    recorded_command = recorded_mcp.get("command") if isinstance(recorded_mcp, dict) else None
    python = mcpfiles.python_prefix(declared_command, recorded_command)
    recorded_settings = (previous or {}).get("claudeSettings")
    recorded_hooks = recorded_settings.get("command") if isinstance(recorded_settings, dict) else None
    # The hooks and the MCP server share one direct interpreter: `uv run` never starts either.
    hooks_python, hooks_warning = mcpfiles.direct_prefix(
        python, recorded_hooks if isinstance(recorded_hooks, list) else None)
    # Registered by default, the whole server; `shared.mcp` only overrides the mount and the
    # prefix. A uvx runtime carries no vendored entry point to call, so there the registration is
    # skipped, not refused.
    mcp = ({"mount": declared["mount"] if declared else MCP_DEFAULT_MOUNT, "command": hooks_python,
            **({"cliFallback": True} if declared and declared.get("cliFallback") else {})}
           if runtime == "vendor" else None)
    mcp_warnings = ([] if mcp or not harnesses else [
        "the MCP server is not registered: `--runtime uvx` carries no vendored entry point; "
        "use `--runtime vendor` to register it"])
    if hooks_warning and harnesses and (mcp or "claude" in harnesses):
        mcp_warnings.append(hooks_warning)
    # A kept prefix wins over the probe, so one that does not run here only warns; a probed one
    # already runs, or nothing does and the fallback has no better advice.
    if (declared_command or recorded_command or recorded_hooks) and harnesses \
            and (mcp or "claude" in harnesses):
        unrunnable = mcpfiles.unrunnable_warning(hooks_python, config_name_for(str(target)))
        if unrunnable:
            mcp_warnings.append(unrunnable)
    try:
        manifest = deploy_tree.load_modules(deploy_tree.source_root())
        modules = deploy_tree.normalize_modules(
            _split(args.modules) or recorded(previous, "modules"), manifest)
        profiles = (_split(args.profiles) or recorded(previous, "profiles")
                    or deploy_tree.profiles_for(modules))
        built = deploy_tree.build_tree(deploy_tree.source_root(), target, modules, harnesses,
                                       runtime, profiles, mcp=mcp, python=python,
                                       hooks_python=hooks_python, projections=projections,
                                       workspace=workspace_declared,
                                       worktree_setup=_worktree_setup(target),
                                       dispatch=dispatch,
                                       opencode_models=_opencode_models(target))
    except (OSError, ValueError) as exc:
        return {"code": "ct-deploy-source", "message": str(exc),
                "remedy": getattr(exc, "remedy", None)
                or "run deploy from a complete quenching checkout or wheel"}, None
    refusal = (_guard_missing(harnesses, built, previous)
               or _link_refusal(target, _destinations(target, built, previous)))
    if refusal:
        return refusal, None
    try:
        built["merged"] = _settings_merge(target, built, previous, keep=args.check)
    except claude_settings.SettingsRefusal as exc:
        return {"code": "ct-deploy-settings", "path": SETTINGS,
                "message": f"{target / SETTINGS} cannot be merged: {exc}; nothing was written",
                "remedy": "fix the file by hand, or remove it, then run the same deploy again"}, None
    wanted = {rel: deploy_tree.mcp_argv(mcp) for rel in built["manifest"].get("mcpFiles", [])} \
        if mcp else {}
    built["mcpMerge"] = _mcp_merge(target, wanted, previous, keep_patterns=args.check)
    if built["mcpMerge"]["opencode"]:
        # What the deploy wrote into the user's `opencode.json`, so a later run takes it out.
        built["manifest"]["opencodeConfig"] = built["mcpMerge"]["opencode"]
    result = plan(target, built, previous, workspace=workspace_declared)
    result["warnings"] = [*result.get("warnings", []), *mcp_warnings, *dispatch_warnings,
                          *_duplicate_key_warnings(target),
                          *built.get("warnings", []),
                          *_identity_hooks_warnings(target),
                          # The plugin this very deploy writes is no absence to warn about.
                          *([] if f"{deploy_tree.OPENCODE_PLUGIN}/package.json" in built["tree"]
                            else deploy_warning(guard_report(str(target), harnesses=harnesses)))]
    regress = None if deploy_tree.self_hosted(target) else regression(
        deploy_tree.source_root(), previous)
    if regress and not regress["known"]:
        result["warnings"] = [f"the target was deployed from source commit {regress['recorded'][:9]}, "
                              "unknown to this source: a regression cannot be ruled out",
                              *result["warnings"]]
    if regress and regress["known"]:
        result["warnings"] = [f"this source does not hold {regress['recorded'][:9]}, the commit the "
                              f"target was deployed from: {len(regress['lost'])} commit(s) would be "
                              "taken back; `--write` refuses without --allow-regress",
                              *result["warnings"]]
    installed = (previous or {}).get("version")
    if isinstance(installed, str) and installed != built["manifest"]["version"]:
        result["warnings"] = [f"the target carries quenching {installed}; this source is "
                              f"{built['manifest']['version']}", *result["warnings"]]
    return None, {"built": built, "result": result, "installed": installed, "modules": modules,
                  "profiles": profiles, "harnesses": harnesses, "runtime": runtime,
                  "hooks_python": hooks_python,
                  "regress": regress if regress and regress["known"] else None}


def _payload(target: Path, state: dict, written: bool) -> dict:
    result, built = state["result"], state["built"]
    return {"ok": not result["conflicts"], "target": str(target),
            "version": built["manifest"]["version"],
            "installedVersion": state["installed"] if isinstance(state["installed"], str) else None,
            "modules": state["modules"],
            "profiles": state["profiles"], "harnesses": state["harnesses"],
            "runtime": state["runtime"],
            "changes": result["changes"], "conflicts": result["conflicts"],
            "warnings": result.get("warnings", []),
            "suggestions": result.get("suggestions", []), "written": written}


def deploy_plan(target: Path, modules: list[str] | None = None) -> tuple[dict | None, dict | None]:
    """`cq deploy --json` for `target`, read-only: `(None, payload)` or `(refusal, None)`.

    The portal's Módulos tab reads this; it never writes, so the same carrier the terminal
    prints is the one shown."""
    target = Path(os.path.abspath(target))
    if not target.is_dir():
        return {"code": "ct-deploy-target", "target": str(target),
                "message": "the target is not a directory"}, None
    args = _parser().parse_args(["--target", str(target), "--check", "--json",
                                 *(["--modules", ",".join(modules)] if modules else [])])
    refusal = _legacy_refusal(target)
    if refusal:
        return refusal, None
    refusal, state = _evaluate(args, target, read_manifest(str(target)))
    if refusal:
        return refusal, None
    return None, _payload(target, state, False)


def write_bootstrap(target: Path, written: list[str] | None = None,
                    skip: set[str] | frozenset[str] = frozenset()) -> list[str]:
    """Write the bootstrap files of `target`, and nothing else, from this `cq`'s own template.

    The paths in `skip` are left as they are. It does not evaluate a deploy, which probes the interpreter prefix `target` declares: from
    `target` it only reads which known harnesses and whether VS Code it declares."""
    previous = read_manifest(str(target))
    harnesses = [h for h in recorded(previous, "harnesses") or HARNESSES if h in HARNESSES]
    vscode = (workspace_settings.declared(str(target))[0]
              or "github" in _projections_option(target)[0])
    files = deploy_bootstrap.files(deploy_tree.source_root(), VERSION, harnesses, vscode)
    files = {rel: item for rel, item in files.items() if rel not in skip}
    return _write_bootstrap(target, {"bootstrap": files}, written)


def main(argv: list[str], before_write=None) -> int:
    """`before_write`, from a caller that outlives its own source (the portal), may return a refusal
    once the tree is built and nothing was written yet."""
    args = _parser().parse_args(argv)
    target = Path(os.path.abspath(args.target))
    if not target.is_dir():
        return refuse({"code": "ct-deploy-target", "target": str(target),
                       "message": "the target is not a directory"}, args.json)
    refusal = _legacy_refusal(target)
    if refusal:
        return refuse(refusal, args.json, [])
    previous = read_manifest(str(target))
    if args.remove:
        return _remove_main(target, previous, args)
    refusal, state = _evaluate(args, target, previous)
    if refusal:
        return refuse(refusal, args.json, [])
    built, result, hooks_python = state["built"], state["result"], state["hooks_python"]
    edited = [change["path"] for change in result["changes"] if change["change"] == "edited"]
    if args.write and edited and not args.force and not result["conflicts"]:
        return refuse({"code": "ct-deploy-edited", "paths": edited,
                       "message": "the target edited files the last deploy wrote; a write would "
                                  "discard those edits, so nothing was written",
                       "remedy": "move each edit to a target-owned skill or into the quenching "
                                 "source, or revert it; rerun with --force to discard the edits"},
                      args.json, edited)
    regress = state["regress"]
    if args.write and regress and not args.allow_regress:
        return refuse({"code": "ct-deploy-regress", "recorded": regress["recorded"],
                       "head": regress["head"], "lost": regress["lost"],
                       "message": f"this source does not hold {regress['recorded'][:9]}, the commit "
                                  "the target was last deployed from; a write would take back "
                                  f"{len(regress['lost'])} commit(s) of the vendored runtime "
                                  "(listed in `lost`); nothing was written",
                       "remedy": "rebase or merge the source onto that commit and rerun, or rerun "
                                 "with --allow-regress to accept the loss"}, args.json,
                      regress["lost"])
    if args.write and result["conflicts"]:
        return refuse({"code": "ct-deploy-unowned", "conflicts": result["conflicts"],
                       "message": "the target holds files no deploy manifest owns, or generated "
                                  "files a symlink takes outside it; nothing was written",
                       "remedy": "move or rename the listed files, or remove them after review; "
                                 "replace a listed symlink by a regular file or folder (--force "
                                 "does not write through it)"},
                      args.json, [f"{c['path']} — {c['why']}" for c in result["conflicts"]])
    written = False
    refusal = before_write() if args.write and before_write else None
    if refusal:
        return refuse(refusal, args.json, [])
    if args.write:
        write(target, built, result, args.prune_legacy)
        written = True
        reopen = _reopen_warning(result["changes"]) if previous else None
        if reopen:
            result["warnings"] = [*result["warnings"], reopen]
        result["suggestions"] = [*result.get("suggestions", []),
                                 "per-user setup the deploy cannot do (not run by the deploy): "
                                 "`.quenching/bootstrap/bootstrap.sh --check` "
                                 "(`bootstrap.cmd` on Windows), then `--write`"]
        compile_warning = _precompile(target, hooks_python)
        if compile_warning:
            result["warnings"] = [*result["warnings"], compile_warning]
    payload = _payload(target, state, written)
    emit(args.json, payload, _human(target, built, result, written))
    if result["conflicts"]:
        return REFUSAL
    if written:
        return OK
    return FINDINGS if result["changes"] else OK


def remove_plan(target: Path, previous: dict) -> dict:
    """What `--remove` deletes and what it keeps, without writing.

    An owned file still holding the recorded bytes leaves; an edited one is kept and reported, so
    removing the surface never discards work done in the target. Seeds (`AGENTS.md`,
    `.agents/quenching.json`) and every target-owned file are never owned, so never listed.
    """
    hashes = _owned_hashes(target, previous)
    changes: list[dict] = []
    for rel in sorted(hashes):
        path = target / rel
        if path.is_file() and _safe_relative(rel):
            changes.append(_change("edited" if _edited(target, rel, hashes[rel], deleting=True)
                                   else "delete", rel))
    listed = previous.get("bootstrap")
    for rel in sorted(listed if isinstance(listed, list) else []):
        if isinstance(rel, str) and _safe_relative(rel) and (target / rel).is_file():
            changes.append(_change("delete", rel))
    merged = _settings_merge(target, {"settings": None, "manifest": {}}, previous)
    if merged and merged["changed"]:
        changes.append(_change("settings", SETTINGS))
    mcp = _mcp_merge(target, {}, previous)
    changes.extend(_change("mcp", item["rel"]) for item in mcp["files"])
    changes.append(_change("delete", MANIFEST))
    return {"changes": changes, "merged": merged, "mcp": mcp}


def _remove_main(target: Path, previous: dict | None, args) -> int:
    if previous is None:
        return refuse({"code": "ct-deploy-remove", "target": str(target),
                       "message": "the target carries no deploy manifest: nothing is owned, so "
                                  "nothing is removed",
                       "remedy": "a surface installed before the manifest existed is removed by "
                                 "reverting the commit that installed it"}, args.json, [])
    listed = previous.get("bootstrap")
    generated = {*_owned_hashes(target, previous), MANIFEST, *(
        rel for rel in (listed if isinstance(listed, list) else []) if isinstance(rel, str))}
    present = _present(target, generated)
    refusal = _link_refusal(target, present | _present(target, {
        SETTINGS, PENDING, WRITTEN, *_mcp_recorded(previous)}))
    if refusal:
        return refuse(refusal, args.json, [])
    conflicts = _escaping(target, present)
    if conflicts:
        return refuse({"code": "ct-deploy-unowned", "conflicts": conflicts,
                       "message": "a symlink takes generated files outside the target; nothing was "
                                  "removed",
                       "remedy": "after review, replace each symlink named above with a regular "
                                 "file or folder holding the same content, then run the same "
                                 "command again"},
                      args.json, [f"{c['path']} — {c['why']}" for c in conflicts])
    try:
        result = remove_plan(target, previous)
    except claude_settings.SettingsRefusal as exc:
        return refuse({"code": "ct-deploy-settings", "path": SETTINGS,
                       "message": f"{target / SETTINGS} cannot be merged: {exc}; nothing was removed",
                       "remedy": "fix the file by hand, or remove it, then run the same command again"},
                      args.json, [])
    kept = [c["path"] for c in result["changes"] if c["change"] == "edited" and not args.force]
    written = False
    if args.write:
        for change in result["changes"]:
            if (change["path"] in (MANIFEST, SETTINGS) or change["path"] in kept
                    or change["change"] == "mcp"):
                continue
            _unlink_owned(target, change["path"])
        merged = result["merged"]
        if merged and merged["changed"]:
            path = target / SETTINGS
            if merged["delete"]:
                path.unlink()
            elif merged["text"] is not None:
                _replace(path, merged["text"].encode("utf-8"))
        _write_mcp(target, result["mcp"])
        (target / MANIFEST).unlink()
        _unlink_owned(target, WRITTEN)
        _unlink_owned(target, PENDING)
        written = True
    warnings = [f"kept {rel}: edited in the target, so it is now the target's own file"
                for rel in kept] + result["mcp"]["warnings"]
    payload = {"ok": True, "target": str(target), "remove": True,
               "installedVersion": previous.get("version"), "changes": result["changes"],
               "kept": kept, "warnings": warnings, "written": written}
    lines = [f"cq deploy --remove — {target}",
             f"  changes: {len(result['changes'])}  kept: {len(kept)}"
             + ("  (removed)" if written else "")]
    lines += [f"  {c['change']:<8} {c['path']}" for c in result["changes"]]
    lines += [f"  warning: {w}" for w in warnings]
    emit(args.json, payload, "\n".join(lines))
    if written:
        return OK
    return FINDINGS
