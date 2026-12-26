"""Out-of-tree access: the worktree slots and the sibling stores, one derivation per client.

The slots (`<parent>/<repo>-slot-*`, or `<primary>/.worktrees/<repo>-slot-*`) and the sibling
stores (`<primary>.*`) live outside the folder a session works in. Every client asks for them in its own artifact: OpenCode under
`external_directory`, Claude Code under `permissions.allow`, the VS Code workspace under
`chat.tools.terminal.*`. The family names one machine's checkout, so its grants live in that
machine's user files (the per-user bootstrap writes them); the project files carry only the `cq`
entry point, the same on every machine. This module derives the family once, from the
repository's git common dir (so a command run inside a slot names the primary's family), and
renders each declaration and the report `cq doctor --access` prints, which reads the project and
the user files together.

Read-only: nothing here writes a file.
"""
from __future__ import annotations

import glob
import json
import os
import subprocess

from quenching.common.git import real_git_path
from quenching.common.jsonc import jsonc_loads
from quenching.common.output import shell_line

OPENCODE = "opencode.json"
CLAUDE = ".claude/settings.json"
CLAUDE_LOCAL = ".claude/settings.local.json"
VSCODE = ".vscode/settings.json"
OPENCODE_GLOBAL_NAMES = ("opencode.json", "opencode.jsonc", "config.json")
BOOTSTRAP_HINT = ("the slot and store grants are per machine: run "
                  "`.quenching/bootstrap/bootstrap.sh --write` (bootstrap.cmd on Windows)")

AUTO_APPROVE = "chat.tools.terminal.autoApprove"
BLOCK_WRITES = "chat.tools.terminal.blockDetectedFileWrites"
BLOCK_VALUE = "never"
NOT_UTF8 = "is not valid UTF-8; save it as UTF-8"

# The `cq` entry point with any arguments: the relative form, the `./` form and the python-prefixed
# form the hooks and the fallback use. VS Code matches the regex against each command of a chain.
VSCODE_AUTO_APPROVE = {
    r"/^\.agents\/quenching\/bin\/cq(\s|$)/": True,
    r"/^\.\/\.agents\/quenching\/bin\/cq(\s|$)/": True,
    r"/^python3? \.agents\/quenching\/bin\/cq(\s|$)/": True,
}

# The Bash rules the deploy appends to `.claude/settings.json`; the file tools get one rule per
# family pattern, so `Read/Edit/Write` name the slots and the stores exactly.
CLAUDE_BASH = (
    "Bash(.agents/quenching/bin/cq:*)",
    "Bash(./.agents/quenching/bin/cq:*)",
    "Bash(python3 .agents/quenching/bin/cq:*)",
    "Bash(python .agents/quenching/bin/cq:*)",
)
CLAUDE_FILE_TOOLS = ("Read", "Edit", "Write")

# The shell patterns the deploy writes under `permission.bash`; OpenCode matches the command text.
OPENCODE_BASH = (
    ".agents/quenching/bin/cq",
    ".agents/quenching/bin/cq *",
    "./.agents/quenching/bin/cq *",
    "python3 .agents/quenching/bin/cq *",
    "python .agents/quenching/bin/cq *",
)

_TIMEOUT = 15


def primary(root: str) -> tuple[str | None, str | None]:
    """`(primary checkout, reason)` from the git common dir: a slot resolves to its primary."""
    try:
        done = subprocess.run(["git", "-C", str(root), "rev-parse", "--git-common-dir"], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as error:
        return None, str(error)
    common = done.stdout.strip()
    if done.returncode != 0 or not common:
        return None, "not a git checkout"
    common = real_git_path(str(root), common)
    if os.path.basename(common) != ".git":
        return None, "the git directory does not end in .git"
    return os.path.dirname(common), None


def patterns(primary_root: str, home: str | None = None) -> list[str]:
    """The family as OpenCode/Claude read it: slots and store, `~/` when under the home dir."""
    path = os.path.abspath(primary_root).replace(os.sep, "/")
    parent, name = path.rsplit("/", 1)
    from quenching.common.slot_paths import INSIDE  # noqa: PLC0415 — `specs status` imports this module

    found = [f"{parent}/{name}-slot-*", f"{path}/{INSIDE}/{name}-slot-*", f"{path}.*"]
    if home:
        home = os.path.normpath(home).replace(os.sep, "/").rstrip("/")
        found = ["~" + item[len(home):] if item.startswith(home + "/") else item
                 for item in found]
    return found


def family_rules(primary_root: str, home: str | None = None) -> list[str]:
    """The `Read/Edit/Write` rules for the family alone: what the user's settings carry."""
    return [f"{tool}({_rule_path(pattern)}/**)" for pattern in patterns(primary_root, home)
            for tool in CLAUDE_FILE_TOOLS]


def opencode_global_paths(env: dict) -> list[str]:
    """Where OpenCode looks for the user's config: `OPENCODE_CONFIG`, then
    `$XDG_CONFIG_HOME/opencode/` (default `~/.config/opencode/`)."""
    paths = [env["OPENCODE_CONFIG"]] if env.get("OPENCODE_CONFIG") else []
    base = env.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return [*paths, *(os.path.join(base, "opencode", name) for name in OPENCODE_GLOBAL_NAMES)]


def claude_user_settings(env: dict) -> str:
    """The user's Claude Code settings file: `$CLAUDE_CONFIG_DIR/settings.json`, else `~/.claude`."""
    base = env.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    return os.path.join(base, "settings.json")


def opencode_allowed(document: dict) -> list[str]:
    """The `external_directory` resources a config allows, in the V1 object form
    (`permission.external_directory`) and the V2 rule list (`permissions`)."""
    found: list[str] = []
    permission = document.get("permission")
    directories = permission.get("external_directory") if isinstance(permission, dict) else None
    if isinstance(directories, dict):
        found += [key for key, value in directories.items() if value == "allow"]
    rules = document.get("permissions")
    if isinstance(rules, list):
        found += [rule["resource"] for rule in rules
                  if isinstance(rule, dict) and rule.get("action") == "external_directory"
                  and rule.get("effect") == "allow" and isinstance(rule.get("resource"), str)]
    return list(dict.fromkeys(found))


def _rule_path(pattern: str) -> str:
    """A family pattern as a Claude permission rule path: `~/` stays, absolute takes `//`."""
    return pattern if pattern.startswith("~/") else "//" + pattern.lstrip("/")


def claude_rules(primary_root: str, home: str | None = None) -> list[str]:
    """The `permissions.allow` rules that name the family and the CLI entry point."""
    return [*CLAUDE_BASH, *family_rules(primary_root, home)]


def vscode_block() -> dict:
    """The workspace keys that stop the terminal prompt and the outside-workspace write block."""
    return {AUTO_APPROVE: dict(VSCODE_AUTO_APPROVE), BLOCK_WRITES: BLOCK_VALUE}


def vscode_snippet() -> str:
    """The JSONC block `cq doctor --access` prints, with the risk it carries in its header."""
    header = (
        "// The quenching terminal access: the `cq` entry point is approved without a prompt,\n"
        "// and `blockDetectedFileWrites: never` stops the outside-workspace write block that the\n"
        "// slots and the sibling stores would otherwise trigger. It applies to every command in\n"
        "// this workspace. `cq doctor --access` checks these keys.\n"
    )
    return header + json.dumps(vscode_block(), indent=2, ensure_ascii=False) + "\n"


def sibling_directories(primary_root: str) -> list[str]:
    """The slot and store directories that exist beside the primary checkout, sorted."""
    path = os.path.normpath(primary_root)
    parent, name = os.path.split(path)
    from quenching.common.slot_paths import inside_dir  # noqa: PLC0415 — as in `patterns`

    found = sorted(glob.glob(os.path.join(glob.escape(parent), glob.escape(name) + "-slot-*")))
    found += sorted(glob.glob(os.path.join(glob.escape(inside_dir(path)), glob.escape(name) + "-slot-*")))
    found += sorted(glob.glob(os.path.join(glob.escape(parent), glob.escape(name) + ".*")))
    return [item for item in found if os.path.isdir(item)]


def copilot_invocation(primary_root: str) -> str:
    """The Copilot CLI invocation: one `--add-dir` per existing sibling directory, never the parent."""
    directories = sibling_directories(primary_root)
    return shell_line(["copilot", *(word for item in directories for word in ("--add-dir", item))])


def _static_parent(pattern: str) -> str:
    """The directory before the first glob segment: the part a moved checkout stops matching."""
    path = os.path.expanduser(pattern)
    kept: list[str] = []
    for part in path.split("/"):
        if any(char in part for char in "*?["):
            break
        kept.append(part)
    return "/".join(kept) or os.sep


def _read_text(path: str) -> tuple[str | None, str | None]:
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read(), None
    except UnicodeDecodeError:
        return None, f"unreadable: {path} {NOT_UTF8}"
    except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
        return None, "absent"
    except OSError as error:
        return None, f"unreadable: {error}"


def _read_json(path: str) -> tuple[dict | None, str | None]:
    text, error = _read_text(path)
    if text is None:
        return None, error
    try:
        document = json.loads(text)
    except ValueError as error:
        return None, f"unreadable: {error}"
    if not isinstance(document, dict):
        return None, "unreadable: the root must be an object"
    return document, None


def _read_jsonc(path: str) -> tuple[dict | None, str | None]:
    text, error = _read_text(path)
    if text is None:
        return None, error
    try:
        document = jsonc_loads(text)
    except ValueError as error:
        return None, f"unreadable: {error}"
    if not isinstance(document, dict):
        return None, "unreadable: the root must be an object"
    return document, None


def _source(path: str, label: str, reader) -> tuple[dict, dict | None]:
    """`({path, state}, document)` for one file the report reads; `document` None unless read."""
    document, error = reader(path)
    state = "present" if document is not None else "absent" if error == "absent" else "unreadable"
    item = {"path": label, "state": state}
    if state == "unreadable":
        item["reason"] = error
    return item, document


def _unread_globals(sources: list[dict]) -> list[str]:
    """The user's global OpenCode files that exist and could not be read; the first source is the
    project's."""
    return [item["path"] for item in sources[1:] if item["state"] == "unreadable"]


def _opencode_report(root: str, wanted: list[str], env: dict) -> dict:
    """The project `opencode.json` (the `cq` shell rules) and, with the user's global config, the
    `external_directory` allows: a pattern held in either counts. A pattern that a `deny` or `ask`
    of the user's global config refuses whole is their choice (`userRules`), not a missing one. A
    rule that refuses only part of a missing pattern is named beside it (`partialRules`), and
    `unwrittenPatterns` are the missing ones the bootstrap leaves unwritten because of it, or all of
    them while a global file is unreadable: a refusal in it would go unseen."""
    from quenching.deploy.opencode_rules import external_access, refused_whole  # noqa: PLC0415

    path = os.path.join(root, OPENCODE)
    document, error = _read_jsonc(path)
    sources = [{"path": OPENCODE, "state": "absent" if error == "absent"
                else "present" if document is not None else "unreadable"}]
    out = {"path": OPENCODE, "state": sources[0]["state"],
           "patterns": [], "missingPatterns": list(wanted), "stalePatterns": [],
           "bash": [], "missingBash": list(OPENCODE_BASH), "sources": sources}
    if error not in (None, "absent"):
        out["reason"] = sources[0]["reason"] = error
    held = opencode_allowed(document) if document is not None else []
    project = list(held)
    configs: list[tuple[bool, dict]] = []
    target = None  # the first global file is the one the bootstrap writes
    mine: dict = {}
    for global_path in dict.fromkeys(opencode_global_paths(env)):
        if not os.path.isfile(global_path):
            continue
        item, global_document = _source(global_path, global_path, _read_jsonc)
        sources.append(item)
        target = target or global_path
        if global_document is not None:
            configs.append((global_path == target, global_document))
            if global_path == target:
                mine = global_document
            held += [p for p in opencode_allowed(global_document) if p not in held]
    home = os.path.expanduser("~")
    writable, lost = external_access(configs, mine, [p for p in wanted if p not in project], home)
    documents = [config for _mine, config in configs]
    chosen = {p: rules for p in lost if (rules := refused_whole(documents, p, home, document or {}))}
    missing = [p for p in wanted if p not in held and p not in chosen]
    partial = {p: lost[p] for p in missing if p in lost}
    unread = _unread_globals(sources)
    out.update(patterns=held, userRules=chosen, partialRules=partial, missingPatterns=missing,
               unwrittenPatterns=[p for p in missing if unread or (p in partial and p not in writable)],
               stalePatterns=[p for p in held if p not in wanted  # `.worktrees/` may not exist yet
                              and not os.path.isdir(_static_parent(p))])
    if document is not None:
        permission = document.get("permission")
        permission = permission if isinstance(permission, dict) else {}
        bash = permission.get("bash")
        shell = list(bash) if isinstance(bash, dict) else []
        out.update(bash=shell, missingBash=[p for p in OPENCODE_BASH if p not in shell])
    return out


def _allow_rules(document: dict | None) -> list[str]:
    permissions = document.get("permissions") if isinstance(document, dict) else None
    allow = permissions.get("allow") if isinstance(permissions, dict) else None
    return [rule for rule in allow if isinstance(rule, str)] if isinstance(allow, list) else []


def _claude_report(root: str, wanted: list[str], env: dict) -> dict:
    """`permissions.allow` across the project settings, the local settings and the user's
    settings: Claude Code combines the three lists, so a rule held in any counts."""
    user = claude_user_settings(env)
    sources: list[dict] = []
    rules: list[str] = []
    for path, label in ((os.path.join(root, CLAUDE), CLAUDE),
                        (os.path.join(root, CLAUDE_LOCAL), CLAUDE_LOCAL), (user, user)):
        item, document = _source(path, label, _read_json)
        if item["state"] == "absent" and label != CLAUDE:
            continue
        sources.append(item)
        rules += [rule for rule in _allow_rules(document) if rule not in rules]
    out = {"path": CLAUDE, "state": sources[0]["state"], "rules": rules,
           "missingRules": [rule for rule in wanted if rule not in rules], "sources": sources}
    if "reason" in sources[0]:
        out["reason"] = sources[0]["reason"]
    return out


def _vscode_report(root: str) -> dict:
    path = os.path.join(root, VSCODE)
    document, error = _read_jsonc(path)
    out = {"path": VSCODE, "state": "absent" if error == "absent" else "present",
           "keys": {key: False for key in (AUTO_APPROVE, BLOCK_WRITES)},
           "autoApprove": {}, "blockDetectedFileWrites": None, "complete": False}
    if document is None:
        if error != "absent":
            out.update(state="unreadable", reason=error)
        return out
    approve = document.get(AUTO_APPROVE)
    approve = approve if isinstance(approve, dict) else {}
    block = document.get(BLOCK_WRITES)
    keys = {key: False for key in (AUTO_APPROVE, BLOCK_WRITES)}
    keys[AUTO_APPROVE] = all(approve.get(pattern) is True for pattern in VSCODE_AUTO_APPROVE)
    keys[BLOCK_WRITES] = block == BLOCK_VALUE
    return {"path": VSCODE, "state": "present", "keys": keys,
            "autoApprove": {pattern: approve[pattern] for pattern in VSCODE_AUTO_APPROVE
                            if pattern in approve},
            "blockDetectedFileWrites": block, "complete": all(keys.values())}


def report(root: str, env: dict | None = None) -> dict:
    """What each client declares today, and what is missing or stale against the live family.
    `env` locates the user's files (`CLAUDE_CONFIG_DIR`, `OPENCODE_CONFIG`, `XDG_CONFIG_HOME`)."""
    env = os.environ if env is None else env
    root = os.path.abspath(root)
    home = os.path.expanduser("~")
    primary_root, reason = primary(root)
    family = {"state": "absent", "reason": reason}
    wanted: list[str] = []
    rules: list[str] = []
    directories: list[str] = []
    invocation = None
    if primary_root:
        wanted = patterns(primary_root, home)
        rules = claude_rules(primary_root, home)
        directories = sibling_directories(primary_root)
        invocation = copilot_invocation(primary_root)
        family = {"state": "present", "primary": primary_root, "patterns": wanted,
                  "directories": directories}
    opencode = _opencode_report(root, wanted, env)
    claude = _claude_report(root, rules, env)
    vscode = _vscode_report(root)
    complete = (family["state"] == "present"
                and not opencode["missingPatterns"] and not opencode["missingBash"]
                and not opencode["stalePatterns"]
                and not claude["missingRules"] and vscode["complete"])
    return {"root": root, "family": family, "opencode": opencode, "claude": claude,
            "vscode": vscode,
            "copilotCli": {"invocation": invocation, "directories": directories},
            "complete": complete}


def summary(value: dict) -> str:
    """One line for the default `cq doctor`: what each client still lacks."""
    family = value["family"]
    if family["state"] != "present":
        return f"access: no family — {family.get('reason')}"
    gaps = []
    for name, item, missing in (("opencode", value["opencode"], "missingPatterns"),
                                ("opencode", value["opencode"], "missingBash"),
                                ("claude", value["claude"], "missingRules")):
        if item[missing]:
            gaps.append(f"{name} {len(item[missing])} missing")
    if value["opencode"]["stalePatterns"]:
        gaps.append(f"opencode {len(value['opencode']['stalePatterns'])} stale")
    if not value["vscode"]["complete"]:
        gaps.append(f"vscode {value['vscode']['state']}")
    gaps += [item["reason"] for item in (*value["opencode"]["sources"], *value["claude"]["sources"],
                                         value["vscode"])
             if item.get("reason", "").endswith(NOT_UTF8)]
    if not gaps:
        gaps.append("complete")
    return ("access: " + ", ".join(gaps)
            + f" — copilot CLI {len(value['copilotCli']['directories'])} dir(s)")


def human(value: dict) -> str:
    """The full `cq doctor --access` text: every client, the VS Code block and the CLI line."""
    lines = [f"cq doctor --access — {value['root']}", ""]
    family = value["family"]
    if family["state"] != "present":
        lines.append(f"family: absent — {family.get('reason')}")
    else:
        lines.append(f"family: {family['primary']}")
        lines.extend(f"  {pattern}" for pattern in family["patterns"])
    unread = _unread_globals(value["opencode"]["sources"])
    for name in ("opencode", "claude", "vscode"):
        item = value[name]
        lines.append(f"{name}: {item['path']} ({item['state']})")
        if "reason" in item:
            lines.append(f"  {item['reason']}")
        for source in item.get("sources", [])[1:]:
            lines.append(f"  also read: {source['path']} ({source['state']})")
            if "reason" in source:
                lines.append(f"    {source['reason']}")
        if name == "opencode":
            for pattern in item["missingPatterns"]:
                line = f"  missing pattern: {pattern}"
                if pattern in item["partialRules"]:
                    line += (f" — your rule(s) {', '.join(item['partialRules'][pattern])} "
                             "refuse part of it")
                if pattern in item["unwrittenPatterns"]:
                    line += ("; the bootstrap does not write it while a global file is unreadable"
                             if unread else "; the bootstrap does not write it over them")
                lines.append(line)
            lines.extend(f"  your choice: {pattern} — your rule(s) {', '.join(rules)} prevail; "
                         "the bootstrap leaves them" for pattern, rules in item["userRules"].items())
            lines.extend(f"  stale pattern: {pattern}" for pattern in item["stalePatterns"])
            lines.extend(f"  missing bash: {pattern}" for pattern in item["missingBash"])
        elif name == "claude":
            lines.extend(f"  missing rule: {rule}" for rule in item["missingRules"])
        else:
            lines.extend(f"  missing key: {key}" for key, present in item["keys"].items()
                         if not present)
    unwritten = value["opencode"].get("unwrittenPatterns", [])
    if unread and unwritten:
        lines += ["", f"remedy: repair {', '.join(unread)} first: a refusal in it may prevail over "
                  "the missing patterns"]
    if [p for p in value["opencode"]["missingPatterns"] if p not in unwritten] or [
            rule for rule in value["claude"]["missingRules"] if rule not in CLAUDE_BASH]:
        lines += ["", f"remedy: {BOOTSTRAP_HINT}"]
    cli = value["copilotCli"]
    lines += ["", "Copilot CLI (no repository-level permission key; launch with):",
              f"  {cli['invocation']}" if cli["invocation"] else "  (not a git checkout)"]
    lines += ["", "VS Code `.vscode/settings.json` (paste under the root object):",
              vscode_snippet()]
    return "\n".join(lines)
