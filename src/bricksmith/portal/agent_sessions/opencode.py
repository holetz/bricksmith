"""OpenCode sessions: the ``session`` table of its local SQLite database, opened read-only."""

from __future__ import annotations

import base64
import shlex
import sqlite3
import time
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from bricksmith.portal.agent_sessions.model import Scan, Session, spec_of
from bricksmith.portal.agent_sessions.scan import under

if TYPE_CHECKING:
    from collections.abc import Sequence

DEFAULT_DB = Path.home() / ".local" / "share" / "opencode" / "opencode.db"
ACTIVE_SECONDS = 120
_QUERY = (
    "select id, parent_id, directory, title, cost, tokens_input, tokens_output, tokens_reasoning, tokens_cache_read,"
    " tokens_cache_write, time_updated, time_archived from session"
)


def web_address(url: str) -> str:
    """Return the scheme, host, port and path of ``url``: a user, a password, a query or a fragment never go in a link.

    An address that does not parse cleanly raises ``ValueError``, with no part of it in the text: a password with an
    unescaped ``/``, ``#`` or ``?`` would otherwise end in the path, or be cut with half of it kept.
    """
    said = "it is not a web address"
    if not url.isprintable() or any(c.isspace() or c == "\\" for c in url):
        raise ValueError(said)
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise ValueError(said) from None
    if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.path + parts.query + parts.fragment:
        raise ValueError(said)
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    return f"{parts.scheme}://{host}{'' if port is None else f':{port}'}{parts.path.rstrip('/')}"


def branch_of(directory: str) -> str:
    """Return the branch a directory's git HEAD names, or an empty string (a worktree's ``.git`` file is followed)."""
    git = Path(directory) / ".git"
    try:
        if git.is_file():
            pointer = git.read_text(encoding="utf-8").strip().removeprefix("gitdir:").strip()
            git = Path(pointer) if Path(pointer).is_absolute() else Path(directory) / pointer
        head = (git / "HEAD").read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return head.removeprefix("ref: refs/heads/") if head.startswith("ref: refs/heads/") else ""


class OpenCode:
    """Read-only adapter over an OpenCode database."""

    name = "opencode"

    def __init__(self, db: Path | None = None, url: str = "", active_seconds: int = ACTIVE_SECONDS) -> None:
        """Keep the database path, the optional web URL (its safe parts) and the seconds a session stays ``active``."""
        self.db, self.active_seconds = db or DEFAULT_DB, active_seconds
        self.url = web_address(url) if url else ""

    def exists(self) -> bool:
        """Return whether the database file is present."""
        return self.db.is_file()

    def read(self, roots: Sequence[Path]) -> Scan:
        """Return the sessions whose directory is a root or under one; subagent rows only count toward their parent."""
        result = Scan()
        try:
            connection = sqlite3.connect(f"file:{self.db}?mode=ro", uri=True, timeout=2)
            try:
                rows = connection.execute(_QUERY).fetchall()
            finally:
                connection.close()
        except sqlite3.Error as error:
            result.failed(self.name, error)
            return result
        children: dict[str, int] = {}
        for row in rows:
            if row[1]:
                children[row[1]] = children.get(row[1], 0) + 1
        now = time.time()
        for row in rows:
            try:
                session = self._session(row, children, roots, now)
            except (TypeError, ValueError):
                result.skipped += 1
                continue
            if session is not None:
                result.sessions.append(session)
        return result

    def _session(self, row: tuple, children: dict[str, int], roots: Sequence[Path], now: float) -> Session | None:
        sid, parent, directory, title, cost, *counts, updated, archived = row
        if parent or not isinstance(directory, str) or not under(directory, roots):
            return None
        last = float(updated) / 1000
        recent = now - last <= self.active_seconds
        state = "ended" if archived else ("active" if recent else "idle")
        branch = branch_of(directory)
        web = ""
        resume = f"cd {shlex.quote(directory)} && opencode --session {shlex.quote(sid)}"
        if self.url:
            encoded = base64.urlsafe_b64encode(directory.encode()).decode().rstrip("=")
            web = f"{self.url}/{encoded}/session/{sid}"
        return Session(
            harness="opencode", id=sid, title=str(title or sid), directory=directory, branch=branch, state=state,
            last_activity=last, subagents=children.get(sid, 0), tokens=sum(int(c or 0) for c in counts) or None,
            cost=float(cost) if cost else None, url=web, resume=resume,
            spec=spec_of(branch),
        )  # fmt: skip
