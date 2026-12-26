"""`cq components migrate` — move a target repository onto the generic `.agents/` layer.

The plan turns the legacy layout, where `.claude/` was the source and `.agents/` a Codex
translation of it, into the generic one: skills in `.agents/skills/<name>/SKILL.md`, references
in `.agents/references/**`, instructions in `AGENTS.md`, configuration in `.agents/quenching.json`,
and a pointer-only `CLAUDE.md` removed (Claude Code 2.1.277+ reads `AGENTS.md`). A nested `.claude/commands/<a>/<b>.md` becomes the flat
skill `<a>-<b>`, and a nested `.agents/skills/<a>/<b>/` folder becomes `<a>-<b>/` whole, its
sibling files with it.

An `.agents/skills/<path>/` or `.agents/references/<rel>` beside a `.claude/` source is a second
editable copy, whatever wrote it — the retired `cq components translate` included: it is a
conflict for the human to settle, and nothing is written. The legacy `openspec-*` skills and
`opsx/` commands are not this migration's and stay where they are.

Without `--write` it only plans: exit 0 with `conformant: true` when there is nothing to do, exit
1 with the operations otherwise. Two editable copies that disagree are a conflict: reported, and
nothing is written. `--write` first reads every file it will rewrite and checks every move and
removal, so a refusal comes before anything changes; then it applies the plan with `git mv` and
`git rm`, so history follows the moved files, then rewrites the citations inside them. Grouping a family under a router also
recomputes every relative Markdown link the run would break. A pending edit stays out of the
index: there the file only changes path, the rewrite stays on disk, and `unstaged` names it for the
person to `git add`. Only with a router does a file the move rewrites, a member's `SKILL.md`, go in
whole, named in `stagedWithEdits`. A file that cannot be
written is named in `unwritten` with what to change, the others are written, and the exit is 1; so
is one that is not UTF-8, which keeps its bytes.
"""
from __future__ import annotations

import difflib
import json
import os
import posixpath
import re
import shutil
import subprocess
import tempfile
import textwrap
from collections.abc import Callable
from pathlib import Path
from urllib.parse import quote, unquote

from quenching.common.deploy import generated_skills, read_manifest
from quenching.common.io import keep_eol
from quenching.common.output import FINDINGS, OK, emit, printable, refuse, shell_line
from quenching.common.prose import mask_code, opens_label, rewrite_prose
from quenching.common.remote import without_credentials
from quenching.common.frontmatter import frontmatter_anomalies, key_name, parse_frontmatter
from quenching.components.commands.bridge import MANIFEST as BRIDGE_MANIFEST
from quenching.components.commands.lint import _split_tools
from quenching.components.families import compute_families

CLAUDE = Path(".claude")
AGENTS = Path(".agents")
SKILLS = AGENTS / "skills"
POINTER = "@AGENTS.md\n"
RESERVED_PREFIX = "quenching-"
TRANSLATION_MANIFESTS = (AGENTS / ".generated-from.json", AGENTS / ".generated-files.json")


def legacy_openspec(rel: str) -> bool:
    """`openspec init` leftovers: clearing them is a human's call, never this migration's."""
    return (rel.startswith((CLAUDE / "commands" / "opsx").as_posix() + "/")
            or rel.startswith((CLAUDE / "skills" / "openspec-").as_posix()))


def flat_destination(rel: str, skill_dirs: set[tuple[str, ...]]) -> str:
    """`a/b/scripts/x.sh` -> `a-b/scripts/x.sh` when `a/b/` is a skill folder: the deepest
    skill folder holding a file owns it, and the whole folder flattens together."""
    parts = tuple(rel.split("/"))
    for depth in range(len(parts) - 1, 0, -1):
        if parts[:depth] in skill_dirs:
            return "/".join(("-".join(parts[:depth]),) + parts[depth:])
    return rel


def _tracked(repo: Path, *paths: Path) -> list[str]:
    """Repo-relative tracked files under `paths`: only what git holds can move with history."""
    done = subprocess.run(["git", "-C", str(repo), "ls-files", "-z", "--",
                           *(p.as_posix() for p in paths)],
                          check=True, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return sorted(name for name in done.stdout.split("\0") if name)


def _bridged(repo: Path) -> set[str]:
    path = repo / BRIDGE_MANIFEST
    if not path.is_file():
        return set()
    try:
        files = json.loads(path.read_text(encoding="utf-8")).get("files", {})
    except (ValueError, AttributeError):
        return set()
    return {rel.split("/", 1)[0] for rel in files}


def _deployed(repo: Path) -> tuple[set[str], set[str]]:
    """What `cq deploy` owns, from `.agents/.quenching-deploy.json`: its file paths and its
    skill names. The migration only moves what the target wrote."""
    files = (read_manifest(str(repo)) or {}).get("files")
    return (set(files) if isinstance(files, dict) else set()), generated_skills(str(repo))


def _owned_by_deploy(rel: str, files: set[str], skills: set[str]) -> bool:
    if rel in files:
        return True
    prefix = SKILLS.as_posix() + "/"
    return rel.startswith(prefix) and rel[len(prefix):].split("/", 1)[0] in skills


def _skill_dirs(paths: list[str]) -> set[tuple[str, ...]]:
    return {tuple(rel.split("/")[:-1]) for rel in paths if rel.split("/")[-1] == "SKILL.md"}


def skill_name(command_relpath: str) -> str:
    """`a/b.md` -> `a-b`: Claude Code discovers only flat skill folders."""
    return command_relpath[:-3].replace("/", "-")


def _bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError:
        return None


def _why(error: OSError | UnicodeDecodeError) -> str:
    if isinstance(error, UnicodeDecodeError):
        return "not UTF-8, left as it was"
    return error.strerror or str(error)


def _links_through(link: Path, stop: Path) -> bool:
    """Whether `link` reaches its content by way of `stop`."""
    while link.is_symlink():
        link = Path(os.path.normpath(link.parent / os.readlink(link)))
        if link == stop:
            return True
    return False


class Plan:
    def __init__(self, repo: Path, tracked: set[str]):
        self.repo = repo
        self.tracked = tracked
        self.ops: list[dict] = []
        self.conflicts: list[dict] = []
        self.renames: dict[str, str] = {}
        self.removed: set[str] = set()
        self.claimed: set[str] = set()

    def remove(self, rel: str, why: str) -> None:
        if rel in self.tracked and rel not in self.removed:
            self.removed.add(rel)
            self.ops.append({"op": "remove", "path": rel, "why": why})

    def reserve(self, src: str, name: str) -> None:
        """`quenching-` belongs to the installed modules: a skill of the target's own that
        carries it is a conflict for the human, never moved or grouped."""
        path = f"{SKILLS.as_posix()}/{name}"
        if not any(c["path"] == path and c["why"] == "reserved prefix" for c in self.conflicts):
            self.conflicts.append({"path": path, "with": src, "why": "reserved prefix"})

    def move(self, src: str, dst: str) -> None:
        skills = SKILLS.as_posix() + "/"
        name = dst[len(skills):].split("/", 1)[0] if dst.startswith(skills) else ""
        if name.startswith(RESERVED_PREFIX):
            self.reserve(src, name)
            return
        if dst in self.claimed or (dst in self.tracked and dst not in self.removed):
            self.conflicts.append({"path": dst, "with": src, "why": "two editable copies"})
            return
        self.claimed.add(dst)
        self.ops.append({"op": "move", "from": src, "to": dst})


def build_plan(repo: Path) -> Plan:
    """The `.claude/` source moves into `.agents/`; a copy already there is a conflict."""
    deployed_files, deployed_skills = _deployed(repo)
    tracked = [rel for rel in _tracked(repo, CLAUDE, AGENTS, Path("CLAUDE.md"), Path("AGENTS.md"))
               if not legacy_openspec(rel) and not _owned_by_deploy(rel, deployed_files,
                                                                    deployed_skills)]
    plan = Plan(repo, set(tracked))
    commands = (CLAUDE / "commands").as_posix() + "/"
    references = (CLAUDE / "references").as_posix() + "/"
    for manifest in TRANSLATION_MANIFESTS:
        plan.remove(manifest.as_posix(), "manifest of the old translation")
    plan.remove((AGENTS / "AGENTS.md").as_posix(), "translation of CLAUDE.md")
    for rel in tracked:
        if rel.startswith(commands) and rel.endswith(".md"):
            dst = (SKILLS / skill_name(rel[len(commands):]) / "SKILL.md").as_posix()
            plan.renames[rel] = dst
            plan.move(rel, dst)
        elif rel.startswith(references):
            plan.move(rel, (AGENTS / "references" / rel[len(references):]).as_posix())
    claude_rules = (CLAUDE / "rules").as_posix() + "/"
    for rel in tracked:
        if rel.startswith(claude_rules):
            # A scoped rule is authored once, in the generic layer; `.claude/rules/` becomes the
            # deploy's generated copy (skipped above when the manifest already owns it).
            plan.move(rel, (AGENTS / "rules" / rel[len(claude_rules):]).as_posix())
    claude_skills = (CLAUDE / "skills").as_posix() + "/"
    bridged = _bridged(repo)
    owned = [rel[len(claude_skills):] for rel in tracked if rel.startswith(claude_skills)
             and rel[len(claude_skills):].split("/", 1)[0] not in bridged
             and rel != BRIDGE_MANIFEST.as_posix()]
    owned_dirs = _skill_dirs(owned)
    for inner in owned:
        dst = (SKILLS / flat_destination(inner, owned_dirs)).as_posix()
        if dst != (SKILLS / inner).as_posix():
            plan.renames[claude_skills + inner] = dst
        plan.move(claude_skills + inner, dst)
    agents_skills = SKILLS.as_posix() + "/"
    for rel in tracked:
        if rel.startswith(agents_skills):
            name = rel[len(agents_skills):].split("/", 1)[0]
            if name.startswith(RESERVED_PREFIX):
                plan.reserve(rel, name)
    nested = [rel[len(agents_skills):] for rel in tracked if rel.startswith(agents_skills)
              and rel not in plan.removed]
    dirs = {d for d in _skill_dirs(nested) if len(d) > 1}
    for inner in nested:
        dst = flat_destination(inner, dirs)
        if dst != inner:
            plan.renames[agents_skills + inner] = agents_skills + dst
            plan.move(agents_skills + inner, agents_skills + dst)
    legacy, home = (CLAUDE / "quenching.json").as_posix(), (AGENTS / "quenching.json").as_posix()
    if legacy in plan.tracked:
        if home in plan.tracked:
            ours = _bytes(repo / legacy)
            if ours is not None and ours == _bytes(repo / home):
                plan.remove(legacy, f"identical to {home}")
            else:
                plan.conflicts.append({"path": home, "with": legacy,
                                       "why": "two configuration files differ"})
        elif (repo / home).exists():
            plan.conflicts.append({"path": home, "with": legacy,
                                   "why": "the home exists but is not tracked"})
        else:
            plan.move(legacy, home)
    claude_md, agents_md = repo / "CLAUDE.md", repo / "AGENTS.md"
    pointer_only = claude_md.is_file() and (_bytes(claude_md) or b"").strip() == POINTER.strip().encode()
    if claude_md.is_file() and pointer_only:
        # Claude Code 2.1.277+ reads AGENTS.md directly; the import is legacy residue.
        if "CLAUDE.md" in plan.tracked:
            plan.remove("CLAUDE.md", "legacy @AGENTS.md pointer; AGENTS.md is read directly")
    elif claude_md.is_file():
        linked = agents_md.is_file() and "CLAUDE.md" in plan.tracked and _links_through(agents_md, claude_md)
        if linked and "AGENTS.md" in plan.tracked:
            plan.remove("AGENTS.md", "a link to CLAUDE.md, which takes its place")
            plan.move("CLAUDE.md", "AGENTS.md")
        elif linked and not claude_md.is_symlink():
            plan.conflicts.append({"path": "AGENTS.md", "with": "CLAUDE.md",
                                   "why": "AGENTS.md is an untracked link to CLAUDE.md, the only copy"})
        elif agents_md.is_file() and _bytes(agents_md) == _bytes(claude_md):
            plan.remove("CLAUDE.md", "duplicate of AGENTS.md; one source remains")
        elif agents_md.is_file():
            plan.conflicts.append({"path": "AGENTS.md", "with": "CLAUDE.md",
                                   "why": "both carry their own instructions"})
        elif "CLAUDE.md" not in plan.tracked:
            plan.conflicts.append({"path": "CLAUDE.md", "with": "AGENTS.md",
                                   "why": "CLAUDE.md is not tracked, so git mv cannot move it"})
        else:
            plan.ops.append({"op": "move", "from": "CLAUDE.md", "to": "AGENTS.md"})
    return plan


def _grant_union(tool_lists: list[list[str]]) -> list[str]:
    """The router's `allowed-tools`: every tool of every flow once, a bare `Bash` standing for
    each scoped `Bash(...)` — the calculation `sk-router-grant` checks."""
    tools = [tool for tools in tool_lists for tool in tools]
    bash_open = "Bash" in tools
    out: list[str] = []
    for tool in tools:
        if tool in out or (bash_open and tool.startswith("Bash(")):
            continue
        out.append(tool)
    return out


def _unreadable_grant(text: str, value: object) -> str | None:
    """What a member's `allowed-tools` holds that would not reach the router: the text the parser
    names as unread, a record, or the inside of a list it did not read."""
    for a in frontmatter_anomalies(text):
        if a["key"] == "allowed-tools" and a["kind"] not in ("comment-stripped", "duplicate-key"):
            return a["detail"]
    if isinstance(value, dict):
        return f"`{', '.join(f'{k}: {v}' for k, v in value.items())}` is a record"
    nested = next((t for t in _split_tools(value) if t.startswith(("[", "{"))), None)
    return f"`{nested}` opens a nested value" if nested else None


def _reads_back(grant: list[str]) -> bool:
    """Whether the router's one `allowed-tools:` line is read as exactly `grant`."""
    line = parse_frontmatter(f"---\nallowed-tools: {', '.join(grant)}\n---\n")
    return _split_tools(line.get("allowed-tools", "")) == grant


def _final_files(plan: Plan) -> dict[str, str]:
    """`{path after the layout plan: path today}` for every tracked file that survives it."""
    moved = {op["from"]: op["to"] for op in plan.ops if op["op"] == "move"}
    return {moved.get(rel, rel): rel for rel in sorted(plan.tracked) if rel not in plan.removed}


def build_routers(plan: Plan) -> list[dict]:
    """The families of the target's own skills that earn a router, read off the layout the plan
    leaves: per family its `kind` (`new` or `existing`), `router`, `members`, `flows`, the `grant`
    union of the members' `allowed-tools`, and the `conflicts` that would stop applying it."""
    final = _final_files(plan)
    skills = SKILLS.as_posix() + "/"
    commands = (CLAUDE / "commands").as_posix() + "/"
    entries = []
    for dst, src in final.items():
        if not (dst.startswith(skills) and dst.endswith("/SKILL.md")
                and dst.count("/") == skills.count("/") + 1):
            continue
        name = dst[len(skills):].split("/", 1)[0]
        try:
            text, unread = (plan.repo / src).read_text(encoding="utf-8"), None
        except (OSError, UnicodeDecodeError) as error:
            text = (_bytes(plan.repo / src) or b"").decode("utf-8", "replace")
            unread = _why(error) if (plan.repo / src).is_file() else None
        entries.append({"command": "/" + name, "path": src, "text": text, "unread": unread,
                        "relpath": src[len(commands):] if src.startswith(commands) else f"{name}/SKILL.md",
                        "frontmatter": parse_frontmatter(text)})
    by_name = {entry["command"].lstrip("/"): entry for entry in entries}
    routers = []
    for family, item in compute_families(entries).items():
        if not item["candidate"]:
            continue
        members = item["members"]
        conflicts = []
        table = _table_flows(by_name[family]["text"]) if item["kind"] == "existing" else set()
        refs = _existing_refs(final, family)
        router = f"{skills}{family}/SKILL.md"
        if item["kind"] == "new" and os.path.lexists(plan.repo / router):
            conflicts.append({"path": router, "with": family, "why": "the file exists but is not tracked"})
        for member, flow in zip(members, item["flows"]):
            if by_name[member]["unread"]:
                conflicts.append({"path": by_name[member]["path"], "with": family,
                                  "why": f"its `allowed-tools` cannot be read: {by_name[member]['unread']}"})
            target = f"{skills}{family}/references/{flow}.md"
            if item["kind"] == "new":
                unread = _unreadable_grant(by_name[member]["text"],
                                           by_name[member]["frontmatter"].get("allowed-tools", ""))
                if unread:
                    conflicts.append({"path": by_name[member]["path"], "with": family,
                                      "why": "its `allowed-tools` cannot be read as a list of tools: "
                                             + unread})
                if target in final or any(path.startswith(target[:-3] + "/") for path in final):
                    conflicts.append({"path": target, "with": member, "why": "two editable copies"})
            elif flow not in table or target not in refs:
                conflicts.append({"path": f"{skills}{member}", "with": family,
                                  "why": "shortcut without a reference in the router"})
        grant = _grant_union([_split_tools(by_name[m]["frontmatter"].get("allowed-tools", ""))
                              for m in members])
        if item["kind"] == "new" and not _reads_back(grant):
            conflicts.append({"path": router, "with": family,
                              "why": "the members' `allowed-tools` do not fit one line read back the same"})
        routers.append({"family": family, "kind": item["kind"], "router": family,
                        "members": members, "flows": item["flows"], "grant": grant,
                        "conflicts": conflicts})
    return routers


TABLE_ROW_RE = re.compile(r"^\|\s*`([a-z0-9-]+)`\s*\|", re.MULTILINE)


def _table_flows(router_text: str) -> set[str]:
    return set(TABLE_ROW_RE.findall(router_text))


def _existing_refs(final: dict[str, str], family: str) -> set[str]:
    """Where the family's references end up: beside the router, wherever they are today."""
    out = set()
    for path in final:
        for old in (f".agents/references/{family}-flows/", f".claude/references/{family}-flows/"):
            if path.startswith(old):
                out.add(f"{SKILLS.as_posix()}/{family}/references/{path[len(old):]}")
        if path.startswith(f"{SKILLS.as_posix()}/{family}/references/"):
            out.add(path)
    return out


def invocation(path: str) -> str | None:
    """`.claude/commands/a/b.md` -> `/a:b`, the name the moved command answered to."""
    prefix = (CLAUDE / "commands").as_posix() + "/"
    return "/" + path[len(prefix):-3].replace("/", ":") if path.startswith(prefix) else None


def rewrite_text(text: str, renames: dict[str, str]) -> str:
    """Rewrite paths and invocations of the moved commands: `/a:b`, and the Skill tool's
    `Skill(skill="a:b")`, `Skill("a:b")`, `Skill(a:b)` and `"skill": "a:b"` forms."""
    for old, new in sorted(renames.items(), key=lambda item: -len(item[0])):
        text = text.replace(old, new)
        name = invocation(old)
        if name and ":" in name:
            flat = Path(new).parent.name
            text = re.sub(r"(?<![\w/.:-])" + re.escape(name) + r"(?![\w:-])", "/" + flat, text)
            bare = re.escape(name[1:])
            text = re.sub(r"(\bSkill\(\s*(?:skill\s*[=:]\s*)?[\"']?/?)" + bare
                          + r"(?=[\"'\s,)])", lambda m: m.group(1) + flat, text)
            text = re.sub(r"([\"']skill[\"']\s*:\s*[\"']/?)" + bare + r"(?=[\"'])",
                          lambda m: m.group(1) + flat, text)
    return (text.replace(".claude/references/", ".agents/references/")
            .replace(".claude/skills/", ".agents/skills/"))


def with_name(text: str, name: str) -> str:
    """Set the frontmatter `name:` to the folder name, which OpenCode requires to match."""
    nl = "\r\n" if text.startswith("---\r\n") else "\n"
    if not text.startswith("---" + nl):
        return f"---{nl}name: {name}{nl}---{nl}" + text
    start = len("---" + nl)
    end = text.find(nl + "---", start - len(nl))
    if end < 0:
        return text
    head = text[start:end + len(nl)] if end >= start else ""
    lines = head.splitlines(keepends=True)
    at = next((i for i, line in enumerate(lines) if key_name(line) == "name"), None)
    if at is not None:
        eol = lines[at][len(lines[at].rstrip("\r\n")):]
        head = "".join(f"name: {name}{eol}" if i == at else line for i, line in enumerate(lines)
                       if i == at or key_name(line) != "name")
    else:
        head = f"name: {name}{nl}" + head
    return "---" + nl + head + text[end + len(nl):]


def _git(repo: Path, *argv: str, index: str | None = None) -> str:
    env = {**os.environ, "GIT_INDEX_FILE": index} if index else None
    return subprocess.run(["git", "--literal-pathspecs", "-C", str(repo), *argv], check=True, env=env,
                          capture_output=True, text=True, encoding="utf-8", errors="replace").stdout


# The `git ls-files -v` tag of a file git was told not to look at, and the marks behind it.
MARKS = {"h": ("assume-unchanged",), "S": ("skip-worktree",), "s": ("assume-unchanged", "skip-worktree")}


def _marked(repo: Path) -> dict[str, tuple[str, ...]]:
    listed = [line for line in _git(repo, "ls-files", "-v", "-z").split("\0") if line]
    return {line[2:]: MARKS[line[0]] for line in listed
            if line[0] in MARKS and os.path.lexists(repo / line[2:])}


def _rm(repo: Path, marks: dict[str, tuple[str, ...]], rel: str, *options: str) -> None:
    """`git rm` of a file or folder; git keeps a `skip-worktree` file unless told `--sparse`."""
    sparse = any("skip-worktree" in names for path, names in marks.items()
                 if path == rel or path.startswith(rel + "/"))
    _git(repo, "rm", "-q", "-r", *options, *(["--sparse"] if sparse else []), "--", rel)


class Writes:
    """Every rewrite of one run. A file the system refuses to write does not stop the others: what
    it should say is kept, later steps build on that, and the output names what is left to change."""

    def __init__(self, repo: Path, edited: set[str], marks: dict[str, tuple[str, ...]]):
        self.repo = repo
        self.edited = edited
        self.marks = marks
        self.with_edits: set[str] = set()
        self.unstaged: set[str] = set()
        self.untouched: set[str] = set()
        self.unwritten: dict[str, str | None] = {}
        self.errors: dict[str, str] = {}

    def fail(self, rel: str, text: str | None, error: OSError | UnicodeDecodeError) -> None:
        self.unwritten[rel] = text
        self.errors[rel] = _why(error)

    def read(self, rel: str) -> str | None:
        """The text `rel` should have by now; None when it cannot be read."""
        if rel in self.unwritten:
            return self.unwritten[rel]
        try:
            return (self.repo / rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            self.fail(rel, None, error)
            return None

    def save(self, rel: str, text: str, whole: bool = False) -> None:
        """Write `rel` and stage it. A file with a pending edit of the person's stays out of the
        index, unless `whole`; one marked for git not to look at stays out even then, its mark kept.
        A symbolic link keeps its own content: the file it leads to is the one rewritten, if tracked."""
        path = self.repo / rel
        if path.is_symlink():
            path = path.resolve()
            if not path.is_relative_to(self.repo.resolve()):
                self.fail(rel, text, OSError("a link to a file outside the repository"))
                return
            rel = path.relative_to(self.repo.resolve()).as_posix()
            if not _git(self.repo, "ls-files", "--", rel):
                self.untouched.add(rel)
                return
        try:
            path.write_text(keep_eol(path, text), encoding="utf-8", newline="")
        except OSError as error:
            self.fail(rel, text, error)
            return
        edited = rel in self.edited
        if rel in self.marks or (edited and not whole):
            self.unstaged.add(rel)
            return
        _git(self.repo, "add", "-f", "--", rel)
        if edited:
            self.edited.remove(rel)
            self.with_edits.add(rel)

    def move(self, src: str, dst: str) -> None:
        (self.repo / dst).parent.mkdir(parents=True, exist_ok=True)
        _git(self.repo, "mv", "--", src, dst)
        for held in (self.unwritten, self.errors, self.marks):
            if src in held:
                held[dst] = held.pop(src)
        for named in (self.edited, self.unstaged, self.with_edits):
            named.discard(dst)
            if src in named:
                named.remove(src)
                named.add(dst)

    def remove(self, folder: str) -> None:
        """Delete a tracked folder `rehearse` found no edit in, `-f` because its move is staged."""
        _rm(self.repo, self.marks, folder, "-f")
        for held in (self.unwritten, self.errors, self.marks):
            for rel in [rel for rel in held if rel.startswith(folder + "/")]:
                del held[rel]

    def unstaged_line(self, rel: str) -> str:
        """Why `rel` is not staged, and the line that stages it and no other file."""
        git = ["git", "--literal-pathspecs", "-C", str(self.repo)]
        marks = self.marks.get(rel, ())
        steps = [[*git, "update-index", f"--no-{name}", "--", rel] for name in marks]
        why = ([f"it is marked {' and '.join(marks)}"] if marks else []) + (
            ["it has an edit of yours, which this stages too"] if rel in self.edited else [])
        return (f"{printable(rel)} — {'; '.join(why)}: "
                + " && ".join(shell_line(step) for step in [*steps, [*git, "add", "-f", "--", rel]]))

    def left(self) -> list[dict]:
        """Per file not written: the error, and each piece of text still to change by hand."""
        return [{"path": rel, "error": self.errors[rel],
                 "changes": [] if text is None else _changes(
                     (self.repo / rel).read_text(encoding="utf-8"), text)}
                for rel, text in sorted(self.unwritten.items())]


def _changes(old: str, new: str) -> list[dict]:
    """The `from` and `to` of each piece that differs: a link destination, a path, a whole line."""
    def differing(a: list[str], b: list[str]) -> list[tuple[list[str], list[str]]]:
        matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
        return [(a[i:j], b[k:m]) for tag, i, j, k, m in matcher.get_opcodes() if tag != "equal"]

    out: list[dict] = []
    for before, after in differing(old.splitlines(), new.splitlines()):
        if len(before) != len(after):
            out.append({"from": "\n".join(before), "to": "\n".join(after)})
            continue
        for was, now in zip(before, after):
            pieces = [re.findall(r"\s+|[][()<>]|[^][()<>\s]+", line) for line in (was, now)]
            out += [{"from": "".join(a), "to": "".join(b)} for a, b in differing(*pieces)]
    return [change for at, change in enumerate(out) if change not in out[:at]]


def _immovable(repo: Path, moves: set[tuple[str, str]], gone: set[str]) -> list[str]:
    """What stops each move, read off the disk and the index. `git mv -n` is not asked: whether it
    wants the destination folder to exist already depends on the git installed."""
    stages: dict[str, set[str]] = {}
    for line in _git(repo, "ls-files", "-s", "-z").split("\0"):
        if line:
            head, rel = line.split("\t", 1)
            stages.setdefault(rel, set()).add(head.split()[2])
    refused = []
    for src, dst in sorted(moves):
        if src not in stages:
            refused.append(f"{src}: git does not track it")
        elif stages[src] != {"0"}:
            refused.append(f"{src}: it has a merge conflict")
        elif not os.path.lexists(repo / src):
            refused.append(f"{src}: it is tracked, but it is not on disk")
        if dst in gone:
            continue
        if os.path.lexists(repo / dst):
            refused.append(f"{dst}: the destination already exists, and {src} would replace it")
        elif dst in stages and (dst != "AGENTS.md" or stages[dst] != {"0"}):
            # An AGENTS.md the person deleted gives way to CLAUDE.md.
            refused.append(f"{dst}: the destination is tracked, though it is not on disk")
    return list(dict.fromkeys(refused))


def rehearse(plan: Plan, places: dict[str, str], gone: set[str],
             marks: dict[str, tuple[str, ...]]) -> tuple[list[str], set[str]]:
    """What would stop the run's removals and moves, found before any of them, and the files with an
    edit not staged. Git is asked about the removals and the edits over a copy of the index with no
    file marked, so an edit in a marked file counts and the mark alone does not."""
    repo, refused = plan.repo, []
    moves = {(op["from"], op["to"]) for op in plan.ops if op["op"] == "move"}
    moves |= {(rel, places[rel]) for rel in plan.tracked - gone if places.get(rel, rel) != rel}
    with tempfile.TemporaryDirectory() as folder:
        index = os.path.join(folder, "index")
        # `copy2`: by the index's own time git tells an edit made in the instant of the last `git add`.
        shutil.copy2(repo / _git(repo, "rev-parse", "--git-path", "index").rstrip("\n"), index)
        for rel, names in marks.items():
            for name in names:
                _git(repo, "update-index", f"--no-{name}", "--", rel, index=index)
        if gone:
            try:
                _git(repo, "rm", "-n", "-q", "--", *sorted(gone), index=index)
            except subprocess.CalledProcessError as error:
                refused += [line for line in without_credentials(error.stderr).splitlines() if line.strip()]
        edited = set(_edited(repo, index))
    refused += _immovable(repo, moves, gone)
    for parent in sorted({parent for _, dst in moves for parent in Path(dst).parents}):
        path = repo / parent
        if parent != Path(".") and (path.is_symlink() or path.exists() and not path.is_dir()):
            refused.append(f"{parent.as_posix()}: a link or a file stands where a folder has to be")
    return refused, edited


def preread(plan: Plan, gone: set[str], grouping: bool, writes: Writes) -> None:
    """Read every file the run rewrites while nothing has moved: one that cannot be read is named
    and left alone. A destination is not read: what it will hold is at the source."""
    filled = {op["to"] for op in plan.ops if op["op"] == "move"}
    moved = {op["from"] for op in plan.ops if op["op"] == "move" and op["to"].endswith(".md")}
    cited = (SKILLS.as_posix() + "/", (AGENTS / "references").as_posix() + "/")
    for rel in sorted(plan.tracked - gone - filled):
        if rel in moved or (grouping and rel.endswith(".md")
                            and (rel.startswith(cited) or rel == "AGENTS.md")):
            writes.read(rel)


def apply(plan: Plan, writes: Writes, whole: bool) -> None:
    """The layout plan. `whole` stages a rewritten file with the person's pending edit, as grouping
    under a router does."""
    repo = plan.repo
    for op in plan.ops:
        if op["op"] == "remove":
            _rm(repo, writes.marks, op["path"])
            writes.marks.pop(op["path"], None)
        elif op["op"] == "move":
            writes.move(op["from"], op["to"])
    for op in plan.ops:
        parent = (repo / op.get("from", op.get("path", ""))).parent
        while parent != repo and parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()
            parent = parent.parent
    targets = {repo / op["to"] for op in plan.ops
               if op["op"] == "move" and op["to"].endswith(".md")}
    for path in sorted(targets):
        rel = path.relative_to(repo).as_posix()
        text = writes.read(rel)
        if text is None:
            continue
        new = rewrite_text(text, plan.renames)
        if path.name == "SKILL.md" and path.parent.parent == repo / SKILLS:
            new = with_name(new, path.parent.name)
        if new != text:
            writes.save(rel, new, whole)
    if not whole:
        writes.unstaged |= writes.edited & {op["to"] for op in plan.ops if op["op"] == "move"}


DESCRIPTION_MAX = 1024
ROUTER_DROPPED_KEYS = ("name", "disable-model-invocation")


def _first_sentence(description: str) -> str:
    flat = " ".join(str(description).split())
    return re.split(r"(?<=[.!?])\s", flat, maxsplit=1)[0].rstrip(".")


def _flow_frontmatter(text: str) -> str:
    """A member becomes a reference: `description`, `allowed-tools` and `argument-hint` stay,
    `name` and `disable-model-invocation` go; the body is untouched."""
    nl = "\r\n" if text.startswith("---\r\n") else "\n"
    if not text.startswith("---" + nl):
        return text
    end = text.find(nl + "---", 3)
    if end < 0:
        return text
    head = text[len("---" + nl):end + len(nl)]
    kept = [line for line in head.splitlines(keepends=True)
            if key_name(line) not in ROUTER_DROPPED_KEYS]
    return "---" + nl + "".join(kept) + text[end + len(nl):]


def _router_skill(family: str, flows: list[tuple[str, dict]], grant: list[str]) -> str:
    """The router's `SKILL.md`: a mechanical description that names every flow, the union
    grant, and the table of flows each pointing at its reference."""
    names = ", ".join(flow for flow, _ in flows)
    description = f"Run one {family} flow: {names}."
    for flow, fm in flows:
        piece = _first_sentence(fm.get("description", ""))
        if piece and len(description) + len(flow) + len(piece) + 4 <= DESCRIPTION_MAX:
            description += f" {flow}: {piece}."
    rows = "\n".join(
        f"| `{flow}` | [references/{flow}.md](.agents/skills/{family}/references/{flow}.md) | "
        f"{_first_sentence(fm.get('description', '')) or flow} |" for flow, fm in flows)
    folded = "\n".join("  " + line for line in
                       textwrap.wrap(description, 96, break_long_words=False) or [description])
    return (f"---\nname: {family}\ndescription: >-\n{folded}\n"
            f"argument-hint: \"[{'|'.join(flow for flow, _ in flows)}] [input]\"\n"
            f"allowed-tools: {', '.join(grant)}\n---\n\n"
            f"# /{family} — one entry point for the {family} flows\n\n"
            "**Input**: `$ARGUMENTS` — an optional flow name, then what that flow takes. The "
            "remaining words go to the flow untouched.\n\n"
            "This skill carries no flow of its own. It picks ONE flow, loads that flow's reference "
            "and follows it as if it were this body.\n\n"
            "**Grant.** The router grants the union of its flows' `allowed-tools`, each declared "
            "in the flow's own reference.\n\n## Workflow\n\n### 1. Pick the flow\n"
            "The first word of `$ARGUMENTS` naming a flow in the table picks it; no flow named, "
            "the request's own words pick it. An input that fits two flows is asked, never "
            "guessed.\n\n| Flow | Reference | Picked when |\n| --- | --- | --- |\n"
            f"{rows}\n\n**Done when:** exactly one flow is chosen, with its input.\n\n"
            "### 2. Load the flow and follow it\n"
            f"Read the chosen flow's reference under `.agents/skills/{family}/references/` whole, "
            "once, and follow it with the input from step 1.\n"
            "**Done when:** the flow ran to its own `Done when:`, or stopped on its own stop "
            "condition.\n\n## Invariants\n\n"
            "- Never run two flows in one invocation.\n"
            "- Never edit what a flow's reference says here: a flow changes in its reference.\n")


def _group_moves(files: list[str], entry: dict) -> tuple[dict[str, str], set[str]]:
    """Where grouping one family takes each file and folder of the generic layer, and the shortcut
    files it deletes. A member's own folder answers as the flow's reference: the folder is gone."""
    home = f"{SKILLS.as_posix()}/{entry['family']}/references"
    moved: dict[str, str] = {}
    deleted: set[str] = set()

    def carry(src: str, dst: str) -> None:
        for rel in files:
            inner = rel[len(src) + 1:] if rel.startswith(src + "/") else ""
            while inner:
                moved.setdefault(f"{src}/{inner}", f"{dst}/{inner}")
                inner = posixpath.dirname(inner)

    if entry["kind"] == "existing":
        old = f"{AGENTS.as_posix()}/references/{entry['family']}-flows"
        moved[old] = home
        carry(old, home)
    for member, flow in zip(entry["members"], entry["flows"]):
        src = f"{SKILLS.as_posix()}/{member}"
        moved[src] = moved[f"{src}/SKILL.md"] = f"{home}/{flow}.md"
        if entry["kind"] == "existing":
            deleted.update(rel for rel in files if rel.startswith(src + "/"))
        else:
            carry(src, f"{home}/{flow}")
    return moved, deleted


# Where a folder of the old layout went, and what answers for a file the plan removes.
LAYOUT = {".claude": ".agents", ".claude/commands": ".agents/skills",
          ".claude/skills": ".agents/skills", ".claude/references": ".agents/references",
          ".claude/rules": ".agents/rules", ".agents": ".agents", ".agents/skills": ".agents/skills"}
HEIRS = {"CLAUDE.md": "AGENTS.md", ".agents/AGENTS.md": "AGENTS.md",
         (CLAUDE / "quenching.json").as_posix(): (AGENTS / "quenching.json").as_posix()}


def _places(plan: Plan, routers: list[dict]) -> tuple[dict[str, str], set[str]]:
    """Where the whole run, layout and grouping, takes each path of today, and the files it
    deletes. A folder left empty answers as its nearest ancestor that has a new home."""
    final = _final_files(plan)
    grouped: dict[str, str] = {}
    gone = set(plan.removed)
    for entry in routers:
        moved, deleted = _group_moves(list(final), entry)
        grouped.update(moved)
        gone.update(final[rel] for rel in deleted)
    layout = {op["from"]: op["to"] for op in plan.ops if op["op"] == "move"}
    leaving = gone | set(layout) | {today for after, today in final.items() if after in grouped}
    folders = dict(LAYOUT)
    for entry in routers:
        folders[f".claude/commands/{entry['family']}"] = f"{SKILLS.as_posix()}/{entry['family']}"
    for old, new in layout.items():
        while not old.startswith(".claude/commands/") and posixpath.basename(old) == posixpath.basename(new):
            old, new = posixpath.dirname(old), posixpath.dirname(new)
            if not old:
                break
            folders.setdefault(old, new)
    places = {**grouped, **{old: new for old, new in HEIRS.items() if old in plan.removed}}
    places.update({old: grouped.get(new, new) for old, new in layout.items()})
    emptied = {parent.as_posix() for rel in leaving for parent in Path(rel).parents} - {"."}
    for folder in emptied:
        if any(path.relative_to(plan.repo).as_posix() not in leaving
               for path in (plan.repo / folder).rglob("*") if not path.is_dir()):
            continue
        near = folder
        while near and near not in folders:
            near = posixpath.dirname(near)
        if near:
            places.setdefault(folder, grouped.get(folders[near], folders[near]))
    return places, gone


_DESTINATION = r"(?:<(?P<angled>[^<>\n]+)>|(?P<bare>(?:[^\s()<>]|\([^\s()]*\))+))"
_INLINE_LINK = re.compile(r"\]\(\s*" + _DESTINATION)
_LINK_DEFINITION = re.compile(r"^[ \t>]*\[(?!\^)[^\]\n]+\]:\s*" + _DESTINATION, re.MULTILINE)
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:")


def _walks(folder: str, spelled: str, stands: Callable[[str], bool]) -> bool:
    """Whether every folder that `spelled` goes through, from `folder`, stands."""
    for step in spelled.split("/")[:-1]:
        folder = posixpath.normpath(posixpath.join(folder, step))
        if not stands(folder):
            return False
    return True


def _relinked(repo: Path, destination: str, src: str, places: dict[str, str],
              made: set[str]) -> str | None:
    """One link destination of the file `src`, as that file spells it once everything moved; None
    when it is no relative path to something on disk. The query and the anchor stay, and so does a
    text that still leads there without going through a folder the run takes away. `made` is the
    folders the run fills."""
    path = re.match(r"[^?#]*", destination).group()
    if not path or path.startswith("/") or _SCHEME.match(path):
        return None
    folder = posixpath.join(repo.as_posix(), posixpath.dirname(src))
    for spelled in (path, unquote(path)):
        target = posixpath.normpath(posixpath.join(folder, spelled))
        if os.path.exists(target):
            break
    else:
        return None
    inside = posixpath.relpath(target, repo.as_posix())
    goal = posixpath.join(repo.as_posix(), places.get(inside, inside))
    after = posixpath.join(repo.as_posix(), posixpath.dirname(places.get(src, src)))

    def stays(path: str) -> bool:
        rel = posixpath.relpath(path, repo.as_posix())
        return rel in made or (rel not in places and os.path.isdir(path))

    if posixpath.normpath(posixpath.join(after, spelled)) == goal and (
            _walks(after, spelled, stays) or not _walks(folder, spelled, os.path.isdir)):
        return destination
    new = posixpath.relpath(goal, after)
    if path.endswith("/") and not goal.endswith(".md"):
        new += "/"
    return (quote(new) if spelled != path else new) + destination[len(path):]


def _map_links(text: str, change: Callable[[str], str]) -> str:
    """`text` with each link destination passed through `change`, in order. The frontmatter and
    the code stay as written."""
    def rewrite(block: str) -> str:
        masked = mask_code(block)
        links = [match for match in _INLINE_LINK.finditer(masked)
                 if opens_label(masked, match.start())]
        links += _LINK_DEFINITION.finditer(masked)
        out, at = "", 0
        for start, end in sorted(match.span(match.lastgroup) for match in links):
            out += block[at:start] + change(block[start:end])
            at = end
        return out + block[at:]

    front = re.match(r"---\n.*?^---(?:\n|\Z)", text, re.DOTALL | re.MULTILINE)
    body = front.end() if front else 0
    return text[:body] + rewrite_prose(text[body:], rewrite)


def read_links(plan: Plan, places: dict[str, str], gone: set[str],
               writes: Writes) -> dict[str, list[str | None]]:
    """Before anything moves: for each tracked `.md`, under the path it ends at, what each of its
    links must say after the run. None is a link the run does not own."""
    repo = plan.repo
    deployed_files, deployed_skills = _deployed(repo)
    bridged = tuple(f"{CLAUDE.as_posix()}/skills/{name}/" for name in _bridged(repo))
    made = {parent.as_posix() for new in places.values() for parent in Path(new).parents}
    links: dict[str, list[str | None]] = {}
    for rel in _tracked(repo, Path(".")):
        path = repo / rel
        if (not rel.endswith(".md") or rel in gone or rel.startswith(bridged)
                or path.is_symlink() or not path.is_file()
                or _owned_by_deploy(rel, deployed_files, deployed_skills)):
            continue
        unread = None
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as error:
            text, unread = (_bytes(path) or b"").decode("utf-8", "replace"), error
        except OSError as error:
            writes.fail(places.get(rel, rel), None, error)
            continue
        broken: list[str] = []
        found: list[str | None] = []

        def note(destination: str, src: str = rel, into: list[str | None] = found,
                 lost: list[str] = broken) -> str:
            into.append(_relinked(repo, destination, src, places, made))
            if into[-1] not in (None, destination):
                lost.append(destination)
            return destination

        _map_links(text, note)
        if unread:
            if broken:
                writes.fail(places.get(rel, rel), None, unread)
        elif any(found):
            links[places.get(rel, rel)] = found
    return links


def write_links(links: dict[str, list[str | None]], writes: Writes) -> None:
    """After everything moved, so no textual rewrite of a path undoes a recomputed link."""
    for rel, found in links.items():
        text = writes.read(rel)
        if text is None:
            continue
        following = iter(found)
        new = _map_links(text, lambda destination: next(following) or destination)
        if new != text:
            writes.save(rel, new)


def _rewrite_citations(repo: Path, family: str, members: list[str], flows: list[str],
                       paths: dict[str, str], writes: Writes) -> None:
    """`/<family>-<flow>` and `/<family>:<flow>` become `/<family> <flow>`, and a moved path
    becomes its new one, in every `.md` the target wrote — never a file the deploy owns."""
    deployed_files, deployed_skills = _deployed(repo)
    listed = subprocess.run(["git", "-C", str(repo), "ls-files", "-z", "--",
                             SKILLS.as_posix(), (AGENTS / "references").as_posix(), "AGENTS.md"],
                            check=True, capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.split("\0")
    ordered = sorted(zip(members, flows), key=lambda pair: -len(pair[0]))
    for rel in sorted(name for name in listed if name.endswith(".md")):
        if _owned_by_deploy(rel, deployed_files, deployed_skills):
            continue
        text = new = writes.read(rel)
        if text is None:
            continue
        for old, dst in sorted(paths.items(), key=lambda item: -len(item[0])):
            new = new.replace(old, dst)
        for member, flow in ordered:
            for form in {f"/{member}", f"/{family}:{flow}", f"/{family}:{flow.replace('-', ':')}"}:
                new = re.sub(r"(?<![\w/.:-])" + re.escape(form) + r"(?![\w:-])",
                             f"/{family} {flow}", new)
        if new != text:
            writes.save(rel, new)


def _edited(repo: Path, index: str) -> list[str]:
    """Tracked files whose content differs from `index`."""
    return [name for name in _git(repo, "diff", "--name-only", "--relative", "-z",
                                  index=index).split("\0") if name]


def apply_router(repo: Path, entry: dict, writes: Writes) -> None:
    """Group one family under its router with `git mv`, so history follows every member."""
    family, members, flows = entry["family"], entry["members"], entry["flows"]
    home = f"{SKILLS.as_posix()}/{family}"
    paths: dict[str, str] = {}
    if entry["kind"] == "existing":
        for old in (f".agents/references/{family}-flows/", f".claude/references/{family}-flows/"):
            for rel in _tracked(repo, Path(old)):
                writes.move(rel, f"{home}/references/{rel[len(old):]}")
            paths[old] = f"{home}/references/"
        for member in members:
            writes.remove(f"{SKILLS.as_posix()}/{member}")
    else:
        described: list[tuple[str, dict]] = []
        for member, flow in zip(members, flows):
            src = f"{SKILLS.as_posix()}/{member}"
            described.append((flow, parse_frontmatter(writes.read(f"{src}/SKILL.md") or "")))
            for rel in _tracked(repo, Path(src)):
                inner = rel[len(src) + 1:]
                dst = (f"{home}/references/{flow}.md" if inner == "SKILL.md"
                       else f"{home}/references/{flow}/{inner}")
                writes.move(rel, dst)
                paths[rel] = dst
            reference = f"{home}/references/{flow}.md"
            flow_text = writes.read(reference)
            if flow_text is not None:
                writes.save(reference, _flow_frontmatter(flow_text), whole=True)
            leftover = repo / src
            while leftover != repo / SKILLS and leftover.is_dir() and not any(leftover.iterdir()):
                leftover.rmdir()
                leftover = leftover.parent
        router = repo / home / "SKILL.md"
        router.write_text(_router_skill(family, described, entry["grant"]), encoding="utf-8")
        _git(repo, "add", "-f", "--", router.relative_to(repo).as_posix())
    _rewrite_citations(repo, family, members, flows, paths, writes)


CONFLICT_REMEDY = ("settle each pair by hand (keep one of the two copies, rename a skill under the "
                   "reserved `quenching-` prefix, or `git add` an untracked file)")


def conflict_lines(conflicts: list[dict]) -> list[str]:
    return [f"{c['path']} vs {c['with']} — {c['why']}" for c in conflicts]


def add_arguments(sp) -> None:
    sp.add_argument("--target", default=".", help="the repository to migrate")
    sp.add_argument("--write", action="store_true", help="apply the plan with git mv / git rm")
    sp.add_argument("--router", action="append", default=[], metavar="FAMILY",
                    help="with --write, group this family's skills under one router "
                         "(repeatable; a family not named is not touched)")
    sp.add_argument("--json", action="store_true", help="machine-readable output")


def cmd_migrate(args, _root: str) -> int:
    repo = Path(os.path.abspath(args.target))
    if subprocess.run(["git", "-C", str(repo), "rev-parse", "--is-inside-work-tree"],
                      capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.strip() != "true":
        return refuse({"code": "ct-migrate-not-git", "target": str(repo),
                       "message": f"{repo} is not a git checkout; the migration moves files "
                                  "with git mv to keep their history"}, args.json)
    plan = build_plan(repo)
    routers = build_routers(plan)
    unknown = sorted(set(args.router) - {entry["family"] for entry in routers})
    if unknown:
        return refuse({"code": "ct-migrate-router-unknown", "families": unknown,
                       "message": "no router candidate with that name: "
                                  + ", ".join(unknown),
                       "remedy": "name a family listed in `routers` of the plan"}, args.json, [])
    chosen = [entry for entry in routers if entry["family"] in args.router]
    if args.write:
        plan.conflicts += [c for entry in chosen for c in entry["conflicts"]]
    if args.write and plan.conflicts:
        return refuse({"code": "ct-migrate-conflict", "conflicts": plan.conflicts,
                       "message": "the plan has conflicts; nothing was written",
                       "remedy": CONFLICT_REMEDY + ", then rerun"}, args.json,
                      conflict_lines(plan.conflicts))
    writes = Writes(repo, set(), {})
    if args.write and (plan.ops or chosen):
        places, gone = _places(plan, chosen)
        marks = _marked(repo)
        refused, edited = rehearse(plan, places, gone, marks)
        if refused:
            return refuse({"code": "ct-migrate-git", "refused": refused,
                           "message": "part of the plan cannot run; nothing was written",
                           "remedy": "settle each file named (commit or undo an edit, move a file away), then rerun"},
                          args.json, refused)
        writes = Writes(repo, edited, marks)
        preread(plan, gone, bool(chosen), writes)
        try:
            links = read_links(plan, places, gone, writes) if chosen else {}
            apply(plan, writes, whole=bool(chosen))
            for entry in chosen:
                apply_router(repo, entry, writes)
            write_links(links, writes)
        except subprocess.CalledProcessError as error:
            return refuse({"code": "ct-migrate-git", "command": shell_line(error.cmd),
                           "message": f"git failed mid-migration: {without_credentials(error.stderr).strip()}",
                           "remedy": "inspect `git status` in the target; the index holds "
                                     "what was applied so far"}, args.json, [])
    pending = [] if args.write else plan.ops
    unwritten = writes.left()
    # The run may have deleted a file after naming it: no suggested line cites a path that is gone.
    unstaged = sorted(rel for rel in writes.unstaged if os.path.lexists(repo / rel))
    payload = {"ok": not plan.conflicts and not unwritten, "target": str(repo),
               "conformant": not plan.ops and not plan.conflicts,
               "operations": plan.ops, "conflicts": plan.conflicts,
               "renames": plan.renames, "routers": routers, "written": bool(args.write and (plan.ops or chosen))}
    if args.write:
        payload["routers"] = [entry for entry in routers if entry not in chosen]
        payload["applied"] = [entry["family"] for entry in chosen]
        payload["unstaged"] = unstaged
        payload["untouched"] = sorted(writes.untouched)
    if chosen and args.write:
        payload["stagedWithEdits"] = sorted(writes.with_edits)
    if unwritten:
        payload |= {"code": "ct-migrate-unwritten", "unwritten": unwritten,
                    "message": f"{len(unwritten)} file(s) could not be rewritten; the rest was applied",
                    "remedy": "make each `changes` by hand, and where it is empty check the paths the "
                              "file cites; the same command will not run again"}
    lines = [f"components migrate — {repo}",
             "  conformant, nothing to align" if payload["conformant"] else
             f"  operations: {len(plan.ops)}  conflicts: {len(plan.conflicts)}"
             + ("  (written)" if payload["written"] else "")]
    for op in plan.ops:
        lines.append("  " + " ".join(f"{k}={printable(v)}" for k, v in op.items()))
    for entry in routers:
        lines.append(f"  router {entry['kind']}: {entry['router']} ({len(entry['members'])} members;"
                     f" apply with --write {shell_line(['--router', entry['family']])})")
    for rel in unstaged:
        lines.append(f"  not staged: {writes.unstaged_line(rel)}")
    for rel in sorted(writes.untouched):
        lines.append(f"  left as it was: {printable(rel)} — a link leads to it, and git does not track it; "
                     "the paths it cites are out of date")
    for rel in sorted(writes.with_edits):
        lines.append(f"  staged with your pending edit: {printable(rel)} — the move takes the whole file")
    for item in unwritten:
        lines.append(f"  not written: {printable(item['path'])} — {item['error']}; "
                     + ("change by hand:" if item["changes"] else "check by hand the paths it cites"))
        lines += [f"    {change['from']} -> {change['to']}" for change in item["changes"]]
    for line in conflict_lines(plan.conflicts):
        lines.append(f"  conflict: {printable(line)}")
    emit(args.json, payload, "\n".join(lines))
    return FINDINGS if pending or plan.conflicts or unwritten else OK
