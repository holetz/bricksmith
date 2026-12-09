"""Coding-agent sessions of a project: read-only adapters for Claude Code and OpenCode, matched by working directory."""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
    from bricksmith.portal.agent_sessions.model import Scan, Session, Source
    from bricksmith.portal.agent_sessions.scan import scan

__all__ = ["Scan", "Session", "Source", "scan"]

__getattr__, __dir__ = lazy_exports(
    __name__, {"Scan": ".model", "Session": ".model", "Source": ".model", "scan": ".scan"}
)
