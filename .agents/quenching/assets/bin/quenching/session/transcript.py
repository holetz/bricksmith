"""Where a session transcript lives, and how a cwd is spelled to find it.

Moved verbatim out of the pre-refactor session script."""
from __future__ import annotations

import json
import os
from collections.abc import Iterable, Iterator
from datetime import datetime
from pathlib import Path

from quenching.common.paths import claude_project_name, claude_project_names

encode_cwd = claude_project_name


def projects_root() -> Path:
    """Return an explicitly configured transcript root or the active platform's root."""
    configured = os.environ.get("QUENCHING_TRANSCRIPTS_ROOT")
    if configured:
        return Path(configured).expanduser()
    return Path.home() / ".claude" / "projects"


NAME_IT = "pass the session id to read another session"


def repository_dirs(cwd: Path) -> list[Path]:
    """`cwd` and its parents up to the checkout's root, then the main checkout when it contains this
    worktree. Outside a repository, `cwd` alone: nothing above it is known to be the same project."""
    from quenching.session.worktrees import _common_dir, _main_path  # circular at module level
    dirs: list[Path] = []
    for p in (cwd, *cwd.parents):
        dirs.append(p)
        if os.path.lexists(p / ".git"):
            common = _common_dir(os.fspath(p))
            main = _main_path(common, os.fspath(p)) if common else None
            return [*dirs, Path(main)] if main and Path(main) in p.parents else dirs
    return [cwd]


def agent_files(directory: Path) -> list[Path]:
    """Every `agent-*.jsonl` of one `subagents/` directory, a workflow's nested ones included, sorted.

    A further `subagents` below belongs to another session: a project directory answers nothing."""
    return sorted(path for path in directory.rglob("agent-*.jsonl")
                  if "subagents" not in path.relative_to(directory).parts)


def session_folder(transcript: Path) -> Path | None:
    """The folder of the session that launched this subagent transcript, or None for a main one."""
    return next((folder.parent for folder in transcript.parents if folder.name == "subagents"), None)


def started_in(transcript: Path) -> str | None:
    """The first `cwd` a transcript records: where its session started, whatever it entered later."""
    try:
        with transcript.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"cwd"' not in line:
                    continue
                try:
                    where = json.loads(line).get("cwd")
                except (ValueError, AttributeError):
                    continue
                if isinstance(where, str) and where:
                    return where
    except OSError:
        pass
    return None


def ran_here(transcript: Path, cwd: Path) -> bool:
    """Whether a transcript is of `cwd`'s repository. The folder name does not say: `a.b`, `a_b`
    and `a/b` share one. A transcript that records no directory is not confirmed."""
    from quenching.session.worktrees import same_repository  # circular at module level
    where = started_in(transcript)
    return where is not None and same_repository(where, cwd)


def claude_timeline(transcript: Path, unseen: list | None = None) -> tuple[list, list]:
    """`(messages, tools)` of a Claude Code transcript as `active_time` reads them.

    A message runs from the record before it (the prompt or the tool result it answers) to its own;
    a call runs from its `tool_use` to its `tool_result`. The pause before a prompt is in neither.

    `unseen` collects the names of the calls that may hold a wait for an approval: a person decided
    it (`permissionDecision.source` `user…`) or the record carries no decision. No record says when
    the answer came, so that wait cannot be cut."""
    messages, tools, pending = [], [], {}
    previous = None
    with transcript.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                rec = json.loads(line)
                kind = rec.get("type")
                at = datetime.fromisoformat(rec["timestamp"].replace("Z", "+00:00")).timestamp()
            except (ValueError, AttributeError, KeyError, TypeError):
                continue
            if kind not in ("user", "assistant"):
                continue
            msg = rec.get("message")
            msg = msg if isinstance(msg, dict) else {}
            content = msg.get("content")
            blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
            if kind == "assistant":
                if previous is not None and msg.get("model") != "<synthetic>":
                    messages.append((previous, at))
                pending.update({b.get("id"): (at, b.get("name")) for b in blocks if b.get("type") == "tool_use"})
            else:
                for block in blocks:
                    if block.get("type") == "tool_result" and (call := pending.pop(block.get("tool_use_id"), None)):
                        tools.append((call[1], call[0], at))
                        decision = rec.get("permissionDecision")
                        source = decision.get("source") if isinstance(decision, dict) else None
                        if unseen is not None and (not source or str(source).startswith("user")):
                            unseen.append(call[1])
            previous = at
    return messages, tools


def newest(files: Iterable[Path]) -> Path | None:
    """The most recent of the files that exist; on a tie, the first."""
    return max((f for f in files if f.is_file()), key=lambda f: f.stat().st_mtime, default=None)


def own_sessions(projects: list[Path], cwd: Path, keep=lambda f: True) -> Iterator[Path]:
    """The sessions in `projects` that ran in `cwd`'s repository, newest first. An id recorded in
    two folders comes once, from the most recent copy that is of this repository and passes `keep`."""
    files = [f for project in projects for f in project.glob("*.jsonl")]
    seen = set()
    for f in sorted(files, key=lambda f: f.stat().st_mtime, reverse=True):
        if f.name not in seen and keep(f) and ran_here(f, cwd):
            seen.add(f.name)
            yield f


def project_dirs(root: Path):
    """`folders(path)`: the existing folders of `path` under `root`, the current spelling first."""
    # .lower(): a Windows drive letter's case is not stable (c:\ vs C:\); the rest is exact.
    # An exact name wins, so two projects that differ only in case never hide each other.
    dirs = [d for d in root.glob("*") if d.is_dir()]
    have = {d.name.lower(): d for d in dirs} | {d.name: d for d in dirs}

    def folders(path) -> list[Path]:
        hits: dict[str, Path] = {}   # by real path: one spelling may be a link to the other
        for name in claude_project_names(path):
            hit = have.get(name) or have.get(name.lower())
            if hit:
                hits.setdefault(os.path.realpath(hit), hit)
        return list(hits.values())
    return folders


def resolve_project_dirs(cwd: Path, beyond: bool = False) -> tuple[list[Path], str]:
    """The transcript directories of `cwd`, nearest first, never above its repository: one, or two
    when both spellings of the same directory exist. The caller still tests each session.

    A subdirectory has no directory of its own and falls back to its checkout, and a worktree inside
    the main checkout to that one. A directory above the repository holds other conversations, so
    only `beyond` (a session already named by its id) walks there. Without it, a directory counts
    only when it holds a session of this repository (`own_sessions`).
    """
    root = projects_root()
    if not root.is_dir():
        return [], f"no transcript root at {root}"
    folders = project_dirs(root)
    unconfirmed: list[Path] = []
    for p in (cwd, *cwd.parents) if beyond else repository_dirs(cwd):
        hits = folders(p)
        if hits and (beyond or next(own_sessions(hits, cwd), None) is not None):
            return hits, "exact" if p == cwd else f"ancestor {p}"
        unconfirmed = unconfirmed or hits
    if unconfirmed:
        where = " or ".join(map(str, unconfirmed))
        return [], f"no transcript in {where} is confirmed as of {cwd}'s repository; {NAME_IT}"
    return [], f"no transcript directory for {cwd} inside its repository; {NAME_IT}"


def resolve_transcript(arg: str | None, cwd: Path) -> tuple[Path | None, str]:
    """An explicit path, a bare session id, or the most recent session of `cwd`'s repository."""
    if arg:
        p = Path(arg).expanduser()
        if p.is_file():
            return p, "explicit path"
        dirs, how = resolve_project_dirs(cwd, beyond=True)
        byid = newest(d / f"{arg}.jsonl" for d in dirs)
        if byid is not None:
            return byid, f"session id in {how} project dir"
        # A sibling worktree has no project dir of its own and no ancestor that is the checkout's,
        # so a session id is also looked up across every project dir: ids are unique.
        root = projects_root()
        hits = sorted(root.glob(f"*/{arg}.jsonl")) if root.is_dir() and "/" not in arg else []
        if len(hits) == 1:
            return hits[0], "session id across project dirs"
        if len(hits) > 1:
            return None, f"session id {arg} is ambiguous across project dirs"
        return None, f"no transcript at {arg}"
    dirs, how = resolve_project_dirs(cwd)
    if not dirs:
        return None, how
    return next(own_sessions(dirs, cwd)), f"most recent in {how} project dir"
