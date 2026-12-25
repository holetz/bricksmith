"""Claude Code sessions: transcripts in ``<home>/projects/<encoded directory>/`` and live files in ``sessions/``."""

from __future__ import annotations

import json
import os
import re
import shlex
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.portal.agent_sessions.model import Scan, Session, spec_of
from bricksmith.portal.agent_sessions.scan import under

if TYPE_CHECKING:
    from collections.abc import Sequence

DEFAULT_HOME = Path.home() / ".claude"


def encode(path: Path) -> str:
    """Return the directory name Claude Code gives a working directory (non-alphanumerics become dashes)."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(path))


def _real(cwd: object) -> str:
    """Return a written working folder with links and ``..`` resolved, or an empty string when it is not one."""
    if not isinstance(cwd, str) or not Path(cwd).is_absolute():
        return ""
    try:
        return os.path.realpath(cwd)
    except (OSError, ValueError):
        return ""


def _epoch(stamp: object) -> float:
    if not isinstance(stamp, str):
        return 0.0
    try:
        return datetime.fromisoformat(stamp).timestamp()
    except ValueError:
        return 0.0


def _alive(pid: object) -> bool:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


#: The counts of a reply that are in the context once it ends: the request (cached or not) and the answer.
_USAGE = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
#: Why a session has no context figure.
NO_REPLY = "no reply with token counts yet"
COMPACTED = "compacted since the last reply"
UNREADABLE = "a later line could not be read"


def _used(usage: dict[str, Any]) -> int:
    return sum(_int(usage.get(f)) for f in _USAGE)


def _in_context(usage: dict[str, Any]) -> int:
    """Return the tokens of the reply's last request: the top-level counts of a reply made of several may be zero."""
    steps = usage.get("iterations")
    messages = (
        [s for s in steps if isinstance(s, dict) and s.get("type") == "message"] if isinstance(steps, list) else []
    )
    return _used(messages[-1] if messages else usage)


def _context(record: dict[str, Any], facts: dict[str, Any]) -> None:
    """Keep the context the main thread's latest record leaves; a subagent's records have a context of their own."""
    if record.get("isSidechain") is True:
        return
    if record.get("subtype") == "compact_boundary" or record.get("isCompactSummary") is True:
        facts["context"], facts["context_gap"] = None, COMPACTED
        return
    message = record.get("message")
    if record.get("type") != "assistant" or not isinstance(message, dict) or not isinstance(message.get("usage"), dict):
        return
    tokens = _in_context(message["usage"])
    if tokens:  # a reply Claude Code writes itself (an interrupt, an API error) counts nothing
        facts["context"], facts["context_gap"] = tokens, ""


class Claude:
    """Read-only adapter over a Claude Code home directory."""

    name = "claude"

    def __init__(self, home: Path | None = None) -> None:
        """Keep the home directory (``~/.claude`` by default)."""
        self.home = home or DEFAULT_HOME

    def exists(self) -> bool:
        """Return whether the home has a ``projects`` directory."""
        return (self.home / "projects").is_dir()

    def _files(self, folder: Path, suffix: str, result: Scan) -> list[Path]:
        """Return the folder's files by name; one that is not there has none, one that cannot be listed is unread."""
        try:
            return sorted(f for f in folder.iterdir() if f.suffix == suffix)
        except (FileNotFoundError, NotADirectoryError):
            return []
        except OSError as error:
            result.failed(self.name, error)
            return []

    def _live(self, result: Scan) -> dict[str, str]:
        """Return the live sessions' ids with their status, for processes still running."""
        live: dict[str, str] = {}
        for file in self._files(self.home / "sessions", ".json", result):
            try:
                data = json.loads(file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                result.skipped += 1  # a session it names would read as ended
                continue
            if isinstance(data, dict) and isinstance(data.get("sessionId"), str) and _alive(data.get("pid")):
                live[data["sessionId"]] = str(data.get("status", ""))
        return live

    def _below(self, names: Sequence[str], result: Scan) -> list[Path]:
        """Return the transcript directories whose name may be that of a folder inside a root, roots' own excluded.

        The encoding loses information: the directory of a neighbour (``proj-x`` beside ``proj``) looks the same, so a
        name alone never places a session.
        """
        prefixes = tuple(f"{name}-" for name in names)
        try:
            return sorted(
                f for f in (self.home / "projects").iterdir() if f.name.startswith(prefixes) and f.name not in names
            )
        except (FileNotFoundError, NotADirectoryError):
            return []
        except OSError as error:
            result.failed(self.name, error)
            return []

    @staticmethod
    def _starts_inside(file: Path, roots: Sequence[Path], result: Scan) -> bool:
        """Return whether the first working folder the transcript names is inside a root.

        Reading stops there, so nothing of another project is kept or counted. A transcript that names none is counted:
        as skipped when something in it could not be read, else as unplaced.
        """
        broken = False
        try:
            with file.open(encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    try:
                        record = json.loads(line)
                    except ValueError:
                        broken = True
                        continue
                    cwd = record.get("cwd") if isinstance(record, dict) else None
                    folder = _real(cwd)
                    if folder:
                        return under(folder, roots)
        except OSError:
            broken = True
        if broken:
            result.skipped += 1
        else:
            result.unplaced += 1
        return False

    def read(self, roots: Sequence[Path]) -> Scan:
        """Return the sessions that ran in a root or in a folder inside one, each once."""
        result = Scan()
        live = self._live(result)
        names = list(dict.fromkeys(encode(root) for root in roots))
        found = [
            self._session(file, roots, live, result)
            for name in names
            for file in self._files(self.home / "projects" / name, ".jsonl", result)
        ]
        found += [
            self._session(file, roots, live, result, below=True)
            for folder in self._below(names, result)
            for file in self._files(folder, ".jsonl", result)
            if self._starts_inside(file, roots, result)
        ]
        once: dict[str, Session] = {}
        for session in sorted((s for s in found if s is not None), key=lambda s: s.last_activity):
            once[session.id] = session
        result.sessions = list(once.values())
        return result

    def _session(
        self, file: Path, roots: Sequence[Path], live: dict[str, str], result: Scan, *, below: bool = False
    ) -> Session | None:
        facts: dict[str, Any] = {"cwd": "", "branch": "", "title": "", "cost": None, "last": 0.0}
        facts |= {"context": None, "context_gap": NO_REPLY}
        tokens, seen, agents = 0, set(), set()
        try:
            with file.open(encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    try:
                        record = json.loads(line)
                    except ValueError:
                        result.skipped += 1
                        facts["context"], facts["context_gap"] = None, UNREADABLE
                        continue
                    if isinstance(record, dict):
                        tokens += self._note(record, facts, seen, agents)
                        _context(record, facts)
        except OSError:
            result.skipped += 1
            return None
        sid = file.stem
        # a transcript from below a root never falls back to the first root, and its folder is read resolved
        directory = _real(facts["cwd"]) if below else facts["cwd"] or str(roots[0])
        if not directory or not under(directory, roots):
            return None
        subdir = file.parent / sid / "subagents"
        count = len(agents) or (len(list(subdir.glob("*.jsonl"))) if subdir.is_dir() else 0)
        status = live.get(sid)
        state = "ended" if status is None else ("active" if status == "busy" else "idle")
        last = facts["last"] or file.stat().st_mtime
        return Session(
            harness="claude", id=sid, title=facts["title"] or sid[:8], directory=directory, branch=facts["branch"],
            state=state, last_activity=last, subagents=count, tokens=tokens or None, cost=facts["cost"],
            resume=f"cd {shlex.quote(directory)} && claude --resume {shlex.quote(sid)}", spec=spec_of(facts["branch"]),
            context=facts["context"], context_gap=facts["context_gap"],
        )  # fmt: skip

    @staticmethod
    def _note(record: dict[str, Any], facts: dict[str, Any], seen: set[str], agents: set[str]) -> int:
        """Fold one record into ``facts``; return the tokens it adds."""
        kind = record.get("type")
        if isinstance(record.get("cwd"), str):
            facts["cwd"] = record["cwd"]
        if isinstance(record.get("gitBranch"), str) and record["gitBranch"]:
            facts["branch"] = record["gitBranch"]
        facts["last"] = max(facts["last"], _epoch(record.get("timestamp")))
        if record.get("isSidechain") is True:
            agents.add(str(record.get("agentId") or record.get("sessionId") or ""))
        if kind == "ai-title" and isinstance(record.get("aiTitle"), str):
            facts["title"] = record["aiTitle"]
        elif kind == "cost-state" and isinstance(record.get("totalCostUSD"), int | float):
            facts["cost"] = float(record["totalCostUSD"])
        elif kind == "assistant" and isinstance(record.get("message"), dict):
            message = record["message"]
            usage = message.get("usage")
            key = message.get("id")
            if isinstance(usage, dict) and key not in seen:
                seen.add(key)
                return _used(usage)
        return 0
