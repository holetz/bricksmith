"""The ``sessions`` panel (work): Claude Code and OpenCode sessions of the project's checkout and its worktrees.

Read-only: the screen lists sessions and copies resume commands; nothing here starts, resumes or stops a session.
Optional ``[portal.sessions]``: ``claude_home``, ``opencode_db``, ``opencode_url`` (adds an "open in OpenCode web"
link) and ``active_seconds`` (how long an OpenCode session stays ``active`` after its last update).
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.errors import ConfigError
from bricksmith.portal.agent_sessions.claude import Claude
from bricksmith.portal.agent_sessions.opencode import ACTIVE_SECONDS, OpenCode, web_address
from bricksmith.portal.agent_sessions.scan import WORKTREES, roots, scan
from bricksmith.portal.panel import Panel, Summary, WrongSetting

if TYPE_CHECKING:
    from collections.abc import Mapping

    from bricksmith.portal.agent_sessions.model import Scan, Source
    from bricksmith.portal.panel import PortalContext, Read

TABLE = "sessions"
#: The name a person knows each source by.
NAMES = {"claude": "Claude Code", "opencode": "OpenCode", WORKTREES: "Git worktrees"}
_KEYS = ("claude_home", "opencode_db", "opencode_url", "active_seconds")


def sources(ctx: PortalContext) -> list[Source]:
    """Build the two adapters from ``[portal.sessions]``; refuse an unknown key or a wrong value.

    A declared store that is not there yet holds no session; one of the wrong kind, a file or a folder, is refused.
    """
    table = ctx.config.tables.get(TABLE, {})
    unknown = sorted(set(table) - set(_KEYS))
    if unknown:
        msg = f"[portal.sessions] has unknown keys: {', '.join(unknown)} (known: {', '.join(_KEYS)})"
        raise ConfigError(msg)
    active = table.get("active_seconds", ACTIVE_SECONDS)
    if not isinstance(active, int) or isinstance(active, bool) or active < 1:
        msg = "[portal.sessions] active_seconds must be a positive integer"
        raise ConfigError(msg)
    for key in ("claude_home", "opencode_db", "opencode_url"):
        if key in table and not (isinstance(table[key], str) and table[key].strip()):
            msg = f"[portal.sessions] {key} must be a non-empty string"
            msg += " that starts with http:// or https://" if key == "opencode_url" else ""
            raise ConfigError(msg)
    claude_home = Path(table["claude_home"]).expanduser() if "claude_home" in table else None
    opencode_db = Path(table["opencode_db"]).expanduser() if "opencode_db" in table else None
    url = table.get("opencode_url", "")
    if claude_home and claude_home.exists() and not claude_home.is_dir():
        msg = "[portal.sessions] claude_home must be a folder, and it names a file"
        raise ConfigError(msg)
    if opencode_db and opencode_db.is_dir():
        msg = "[portal.sessions] opencode_db must be a file, and it names a folder"
        raise ConfigError(msg)
    try:
        web_address(url or "http://localhost")
    except ValueError:
        msg = "[portal.sessions] opencode_url must be a web address that starts with http:// or https://"
        raise ConfigError(msg) from None
    return [Claude(claude_home), OpenCode(opencode_db, url, active)]


def read_all(ctx: PortalContext) -> tuple[Scan, list[Path]]:
    """Scan every source over the project's roots; return the scan and the roots, a failed list of worktrees unread."""
    found, missing = roots(ctx.project)
    scanned = scan(sources(ctx), found)
    if missing is not None:
        scanned.unread.append(missing)
    return scanned, found


class Sessions(Panel):
    """The agent sessions of the project."""

    id = "sessions"
    title = "Agent sessions"
    section = "development"
    order = 10
    icon = "sessions"
    screen = Path(__file__).parent.parent / "static" / "screens" / "sessions.js"
    source = "Claude Code transcripts (~/.claude/projects) and the OpenCode database"
    cli = "claude --resume <session> / opencode --session <session>  (run in the session's directory)"

    def available(self, ctx: PortalContext) -> str | None:
        """Say why when a setting is wrong or neither harness has any storage on this machine."""
        try:
            declared = sources(ctx)
        except ConfigError as error:
            return WrongSetting(error)
        if not any(s.exists() for s in declared):
            return "no Claude Code or OpenCode session storage found on this machine"
        return None

    def summary(self, ctx: PortalContext) -> Summary:
        """Report ``running`` while a session is active, else ``unknown`` when something was not read, else ``ok``.

        The stores belong to the machine: read whole and with no session of this project, the panel is ``unset``.
        """
        scanned, _ = read_all(ctx)
        found = scanned.sessions
        other = ""
        if scanned.elsewhere:
            noun = "transcript" if scanned.elsewhere == 1 else "transcripts"
            other = f" · {scanned.elsewhere} {noun} of another folder left out"
        if not found and not scanned.partial:
            return Summary("unknown", text=f"no session yet{other}", source=self.source, unset=True)
        active = sum(1 for s in found if s.state == "active")
        text = f"{active} active of {'the ' if scanned.unread else ''}{len(found)} sessions"
        text += " read" if scanned.unread else ""
        text = text if found else "no session read"
        text += "".join(f" · {NAMES.get(u.source, u.source)} could not be read" for u in scanned.unread)
        text += f" · {scanned.skipped} unreadable skipped" if scanned.skipped else ""
        if scanned.unplaced:
            noun = "transcript" if scanned.unplaced == 1 else "transcripts"
            text += f" · {scanned.unplaced} {noun} with no working folder left out"
        text += other
        state = "running" if active else "unknown" if scanned.partial else "ok"
        return Summary(state, text=text, source=self.source)

    def reads(self) -> Mapping[str, Read]:
        """One read, ``list``."""
        return {"list": self.list}

    @staticmethod
    def list(ctx: PortalContext, _query: Mapping[str, str]) -> dict[str, Any]:
        """Return the sessions, the count per state, the sources not read and the counts of what was left out."""
        found, where = read_all(ctx)
        counts = {state: sum(1 for s in found.sessions if s.state == state) for state in ("active", "idle", "ended")}
        return {
            "sessions": [s.payload() for s in found.sessions],
            "counts": counts,
            "skipped": found.skipped,
            "unplaced": found.unplaced,
            "elsewhere": found.elsewhere,
            "unread": [
                {"source": u.source, "title": NAMES.get(u.source, u.source), "reason": u.reason} for u in found.unread
            ],
            "roots": [str(r) for r in where],
        }


PANEL = Sessions()
