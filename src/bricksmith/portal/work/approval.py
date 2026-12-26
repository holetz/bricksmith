"""What an approval covers: the title and the text of the sections a page showed, as a version a later read can compare.

The page of a spec carries :func:`text_version` of what it showed and the approval sends it back. ``## Discoveries``
collects notes while the spec is built, so it is no part of what a person approves, as in the launcher's own version.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping

    from bricksmith.portal.work.models import SpecDetail

#: The command a person runs to approve without the portal.
COMMAND = "cq specs record {spec} approved --set by=human"
#: Why a portal that an agent runs takes no approval.
AGENT = (
    "This portal was started by an agent, and an agent does not approve for a person. "
    "Run the command in a terminal of your own, or start the portal from it and approve here."
)
NOTES = "Discoveries"


def _digest(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()[:32]


def text_version(detail: SpecDetail) -> dict[str, Any] | None:
    """Return the version of the title and the written sections, or ``None`` when one of them was not read."""
    if any(heading != NOTES for heading in detail.unread):
        return None
    written = {h: _digest(body) for h, body in detail.bodies.items() if h != NOTES and body.strip()}
    return {"title": _digest(detail.summary.title), "sections": written}


def is_version(value: object) -> bool:
    """Tell whether ``value`` has the shape :func:`text_version` gives."""
    if not isinstance(value, dict) or not isinstance(value.get("title"), str):
        return False
    sections = value.get("sections")
    return isinstance(sections, dict) and all(isinstance(v, str) for v in sections.values())


def changes(seen: Mapping[str, Any], now: Mapping[str, Any]) -> list[str]:
    """Return what differs between two versions: ``title`` and the headings, those of ``now`` first."""
    title = ["title"] if seen["title"] != now["title"] else []
    headings = dict.fromkeys([*now["sections"], *seen["sections"]])
    return title + [h for h in headings if seen["sections"].get(h) != now["sections"].get(h)]


__all__ = ["AGENT", "COMMAND", "changes", "is_version", "text_version"]
