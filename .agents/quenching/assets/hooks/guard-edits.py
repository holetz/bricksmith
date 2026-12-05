"""PreToolUse(Edit|Write|...) block-level guard over the files an editing tool is about to write.
It denies, with the reason:

* a path on the generated surface: what `cq deploy` writes, as listed in the
  `generated` key of the `rules.json` the deploy leaves beside this body. No `rules.json`, nothing is denied;
* a path under `.specs/` while the repository declares `backend: git`;
* in a linked worktree that carries the primary-checkout marker `adopt-worktree` writes in its git
  dir, a path inside the primary checkout and outside the session's worktree;
* `context: fork` introduced in a plugin skill source, outside `FORK_ALLOWED`;
* a `haiku` model introduced in the import-memory sources;
* content that introduces a match of a generic leak pattern (a provider token, a private key, a tax
  id, hidden Unicode), outside test and fixture paths. The patterns are the leak scanner's, loaded
  by path from `leak_patterns.py` without importing the `cq` package; the reason names the label
  and never the text that matched.

"Introduced" means the resulting text holds more occurrences than the current one. The root judged
is the edited file's own (the first ancestor carrying `.git`), not the process's: one session edits
sibling worktrees. Reasons name only the root-relative path.

It also warns, without blocking, when a `Write` lands outside the session's root, outside any
repository and outside a scratchpad: the constant message cites `ephemeral-writes.md`.

Reads Claude's `tool_input` and Copilot's `toolArgs` (an object or JSON text); a patch comes as the
whole argument, or under `input`, `patch` or OpenCode's `patchText`. Runs under Claude
Code and the GitHub Copilot harness; a harness that ignores the matcher reaches the body with every
tool, so a call to a tool that does not edit is let through. Fails open: unparseable input or any
crash prints `{}`.
"""
import importlib.util
import json
import os
import re
import sys

EDIT_TOOLS = frozenset((
    "Edit", "Write", "MultiEdit", "NotebookEdit",
    "edit", "create", "str_replace_editor", "apply_patch",
    "create_file", "replace_string_in_file", "multi_replace_string_in_file",
    "insert_edit_into_file", "edit_notebook_file", "createFile", "editFiles",
))
CONFIGS = (".claude/quenching.json", ".agents/quenching.json")
SKILL_SOURCES = "quenching/skills/"
IMPORT_MEMORY = ("quenching/skills/quenching-knowledge/references/import-memory.md",
                 "quenching/skills/quenching-knowledge/references/knowledge-import-memory/")
# The minimal building cycle, the one command whose review lives in the PR.
FORK_ALLOWED = (SKILL_SOURCES + "quenching-specs-cycle/SKILL.md",)
FORK = re.compile(r"""^[ \t]*context:[ \t]*["']?fork["']?[ \t\r]*(?:#.*)?$""", re.M)
HAIKU = re.compile(r"""\bmodel["']?[ \t]*[:=][ \t]*["'`]?(?:claude-)?haiku""", re.I)
FRONTMATTER = re.compile(r"\A\ufeff?---[ \t]*\r?\n(.*?)^---[ \t]*\r?$", re.M | re.S)
PATCH_FILE = re.compile(r"^\*\*\* (?:(?:Add|Update|Delete) File|Move to): (.+?)[ \t\r]*$")
PATH_KEYS = ("file_path", "filePath", "path", "notebook_path")
CONTENT_KEYS = ("content", "file_text", "new_source")
OLD_KEYS = ("old_string", "oldString", "old_str")
NEW_KEYS = ("new_string", "newString", "new_str")
FRAGMENT_KEYS = ("code", "newCode", "insert_text", *NEW_KEYS)
PRIMARY_MARKER = "quenching-primary"
WRITE_TOOLS = frozenset(("Write", "create", "create_file", "createFile"))
PRIMARY_REASON = ("quenching: this session works in a linked worktree and this path is in the "
                  "primary checkout, outside it. Edit the same relative path inside the "
                  "worktree; a deliberate write to the primary goes through `git -C`.")
EPHEMERAL_WARNING = ("quenching: this file is written outside the project and outside the session "
                     "scratchpad. A file that can be remade belongs in the session scratchpad, "
                     "else in the declared durable-ignored area: see "
                     "/docs/standards/agents/ephemeral-writes.md")


def _leak_patterns():
    """The leak scanner's generic patterns, loaded by path from the `cq` payload beside the hooks
    (the same layout in the source tree and in `.agents/quenching/assets/`); None when absent."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "bin", "quenching",
                        "common", "leak_patterns.py")
    if not os.path.isfile(path):
        return None
    spec = importlib.util.spec_from_file_location("quenching_leak_patterns", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def leak_reason(rel: str, before: str, after: str) -> str | None:
    patterns = _leak_patterns()
    if patterns is None or patterns.exempt(rel):
        return None
    held = set(patterns.scan_generic(before))
    labels = [label for label in patterns.scan_generic(after) if label not in held]
    if not labels:
        return None
    return (f"quenching: the text written to `{rel}` matches the leak gate ({', '.join(labels)}). "
            "Remove the secret or identifier and write again; the match is not repeated here.")


def _first(args: dict, keys) -> str | None:
    return next((args[key] for key in keys if isinstance(args.get(key), str)), None)


def arguments_of(event: dict):
    """The tool arguments, from Claude's `tool_input` or Copilot's `toolArgs`. An `apply_patch`
    call may carry the patch itself as the whole argument."""
    args = event.get("tool_input")
    if args is None:
        args = event.get("toolArgs")
    if isinstance(args, str) and not args.lstrip().startswith("***"):
        args = json.loads(args)
    return {"input": args} if isinstance(args, str) else args


def _patch_changes(text: str) -> list[tuple[str, dict]]:
    changes: list[tuple[str, dict]] = []
    for line in text.splitlines():
        header = PATCH_FILE.match(line)
        if header:
            changes.append((header.group(1), {"old": [], "new": []}))
        elif changes and line.startswith(("+", "-")):
            changes[-1][1]["new" if line[0] == "+" else "old"].append(line[1:])
    return [(path, {"fragments": ("\n".join(c["old"]), "\n".join(c["new"]))}) for path, c in changes]


def _change_of(args: dict) -> dict:
    old, new = _first(args, OLD_KEYS), _first(args, NEW_KEYS)
    if old is not None and new is not None:
        return {"replace": [(old, new, bool(args.get("replace_all") or args.get("replaceAll")))]}
    content = _first(args, CONTENT_KEYS)
    if content is not None:
        return {"content": content}
    return {"fragments": ("", _first(args, FRAGMENT_KEYS) or "")}


def changes_of(args: dict) -> list[tuple[str, dict]]:
    """`(path, change)` for every file the call writes."""
    patch = _first(args, ("input", "patch", "patchText"))
    if patch is not None and "*** " in patch:
        return _patch_changes(patch)
    path = _first(args, PATH_KEYS)
    changes: list[tuple[str, dict]] = []
    for key in ("edits", "replacements"):
        items = args.get(key)
        for item in items if isinstance(items, list) else ():
            own = _first(item, PATH_KEYS) or path
            if own:
                changes.append((own, _change_of(item)))
    if not changes and path:
        changes.append((path, _change_of(args)))
    files = args.get("files")
    changes += [(item, {"fragments": ("", "")}) for item in (files if isinstance(files, list) else ())
                if isinstance(item, str)]
    merged: dict[str, dict] = {}
    for own, change in changes:
        if own in merged and "replace" in merged[own] and "replace" in change:
            merged[own]["replace"] += change["replace"]
        else:
            merged[own] = change
    return list(merged.items())


def _read(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace", newline="") as handle:
            return handle.read().replace("\r\n", "\n")
    except OSError:
        return None


def texts_of(path: str, change: dict) -> tuple[str, str, bool]:
    """`(before, after, whole)`: the file before and after the change, or, with no file or no
    match to apply it to, the fragments the call carries."""
    current = _read(path)
    if "content" in change:
        return current or "", change["content"].replace("\r\n", "\n"), True
    if "fragments" in change:
        return (*change["fragments"], False)
    result = current
    for old, new, every in change["replace"]:
        old, new = old.replace("\r\n", "\n"), new.replace("\r\n", "\n")
        if result is None or not old or old not in result:
            return ("\n".join(item[0] for item in change["replace"]),
                    "\n".join(item[1] for item in change["replace"]), False)
        result = result.replace(old, new) if every else result.replace(old, new, 1)
    return current, result, True


def introduces(pattern: re.Pattern, before: str, after: str) -> bool:
    return len(pattern.findall(after)) > len(pattern.findall(before))


def _frontmatter(text: str) -> str:
    found = FRONTMATTER.match(text)
    return found.group(1) if found else ""


def root_of(path: str) -> str | None:
    directory = os.path.dirname(path)
    while True:
        if os.path.exists(os.path.join(directory, ".git")):
            return directory
        parent = os.path.dirname(directory)
        if parent == directory:
            return None
        directory = parent


def _json(path: str):
    text = _read(path)
    return None if text is None else json.loads(text.lstrip("\ufeff"))


def _rules():
    """`_rules.py` beside this body, loaded once per process by path."""
    module = sys.modules.get("quenching_hook_rules")
    if module is None:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_rules.py")
        spec = importlib.util.spec_from_file_location("quenching_hook_rules", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        sys.modules["quenching_hook_rules"] = module
    return module


def generated(root: str, rel: str) -> bool:
    """Whether `rel` is on the generated surface. That surface lives under dot directories only
    (`test_deploy_hook_rules.py` holds the deploy to it), so any other path reads no `rules.json`."""
    if not rel.startswith("."):
        return False
    listed = _rules().generated(root)
    key = os.path.normcase(rel)
    return (any(key == os.path.normcase(item) for item in listed.get("files", ()))
            or any(key.startswith(os.path.normcase(item)) for item in listed.get("prefixes", ())))


def git_backend(root: str) -> bool:
    for name in CONFIGS:
        path = os.path.join(root, name)
        if os.path.isfile(path):
            document = _json(path)
            return isinstance(document, dict) and document.get("backend") == "git"
    return False


def judge(path: str, change: dict) -> str | None:
    """The reason to deny writing `path` (absolute), or None."""
    root = root_of(path)
    if root is None:
        return None
    rel = os.path.relpath(path, root).replace(os.sep, "/")
    if generated(root, rel):
        return (f"quenching: `{rel}` is generated by `cq deploy`, so an edit there is lost on the "
                "next deploy. Edit its source (the plugin source, or the repository's own "
                "`.agents/skills/` or `.agents/rules/`) and run `cq deploy --write`.")
    if rel.startswith(".specs/") and git_backend(root):
        return (f"quenching: `{rel}` is not the spec store: this repository declares `backend: "
                "git`. Write specs through `cq specs` or the `quenching` MCP tools.")
    before, after, whole = texts_of(path, change)
    leaked = leak_reason(rel, before, after)
    if leaked:
        return leaked
    if not (rel.startswith(SKILL_SOURCES) and rel.endswith(".md")):
        return None
    memory = rel == IMPORT_MEMORY[0] or rel.startswith(IMPORT_MEMORY[1])
    if memory and introduces(HAIKU, before, after):
        return (f"quenching: `{rel}` must never downgrade classification or executor sub-agents "
                "to `haiku`.")
    if whole:
        before, after = _frontmatter(before), _frontmatter(after)
    if rel not in FORK_ALLOWED and introduces(FORK, before, after):
        return (f"quenching: `{rel}` must not add `context: fork` beside a mid-flow gate; the "
                "minimal building cycle is the only documented exception.")
    return None


def base_of(event: dict) -> str:
    """Where a relative path starts: the event's `cwd`, else the project root, resolved as the
    deployed line resolves it."""
    for found in (event.get("cwd"), os.environ.get("CLAUDE_PROJECT_DIR"),
                  os.environ.get("COPILOT_PROJECT_DIR")):
        if isinstance(found, str) and found:
            return found
    return root_of(os.path.join(os.getcwd(), "_")) or os.getcwd()


def _git_dir(root: str) -> str | None:
    """The git dir of a checkout: `.git` itself, or the one a linked worktree's `.git` file names."""
    dot = os.path.join(root, ".git")
    if os.path.isdir(dot):
        return dot
    text = _read(dot)
    if text is None or not text.startswith("gitdir:"):
        return None
    return os.path.normpath(os.path.join(root, text[len("gitdir:"):].strip()))


def _inside(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([os.path.normcase(path), os.path.normcase(root)]) == os.path.normcase(root)
    except ValueError:
        return False


def primary_of(session_root: str) -> str | None:
    """The primary checkout `adopt-worktree` recorded for this linked worktree, or None."""
    git_dir = _git_dir(session_root)
    text = _read(os.path.join(git_dir, PRIMARY_MARKER)) if git_dir else None
    return text.strip() or None if text is not None else None


def escapes_to_primary(session_root: str | None, path: str) -> bool:
    primary = primary_of(session_root) if session_root else None
    if not primary:
        return False
    real, home, main = (os.path.realpath(item) for item in (path, session_root, primary))
    return _inside(real, main) and not _inside(real, home)


def ephemeral(session_root: str | None, path: str) -> bool:
    """A write outside the session's root, outside any repository and outside a scratchpad."""
    if session_root and _inside(os.path.realpath(path), os.path.realpath(session_root)):
        return False
    if root_of(path) is not None:
        return False
    return "scratchpad" not in os.path.normcase(path).replace("\\", "/").split("/")


def decide(raw: str) -> dict:
    event = json.loads(raw)
    tool = event.get("tool_name") or event.get("toolName")
    if tool and tool not in EDIT_TOOLS:
        return {}
    args = arguments_of(event)
    if not isinstance(args, dict) or args.get("command") == "view":
        return {}
    base = base_of(event)
    session_root = root_of(os.path.join(base, "_"))
    warn = False
    for path, change in changes_of(args):
        path = os.path.normpath(os.path.join(base, path))
        reason = (PRIMARY_REASON if escapes_to_primary(session_root, path) else None) or judge(path, change)
        if reason:
            return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                           "permissionDecision": "deny",
                                           "permissionDecisionReason": reason}}
        warn = warn or (tool in WRITE_TOOLS and ephemeral(session_root, path))
    if warn:
        return {"systemMessage": EPHEMERAL_WARNING,
                "hookSpecificOutput": {"hookEventName": "PreToolUse",
                                       "additionalContext": EPHEMERAL_WARNING}}
    return {}


def main() -> None:
    try:
        out = decide(sys.stdin.read())
    except Exception:
        out = {}
    print(json.dumps(out))


if __name__ == "__main__":
    main()
