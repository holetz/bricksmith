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

    def read(self, roots: Sequence[Path]) -> Scan:
        """Return the sessions of every root's transcript directory, whose ``cwd`` is under a root."""
        result = Scan()
        live = self._live(result)
        for root in roots:
            for file in self._files(self.home / "projects" / encode(root), ".jsonl", result):
                session = self._session(file, roots, live, result)
                if session is not None:
                    result.sessions.append(session)
        return result

    def _session(self, file: Path, roots: Sequence[Path], live: dict[str, str], result: Scan) -> Session | None:
        facts: dict[str, Any] = {"cwd": "", "branch": "", "title": "", "cost": None, "last": 0.0}
        tokens, seen, agents = 0, set(), set()
        try:
            with file.open(encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    try:
                        record = json.loads(line)
                    except ValueError:
                        result.skipped += 1
                        continue
                    if isinstance(record, dict):
                        tokens += self._note(record, facts, seen, agents)
        except OSError:
            result.skipped += 1
            return None
        sid = file.stem
        directory = facts["cwd"] or str(roots[0])
        if not under(directory, roots):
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
                return sum(_int(usage.get(f)) for f in (
                    "input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens",
                ))  # fmt: skip
        return 0
