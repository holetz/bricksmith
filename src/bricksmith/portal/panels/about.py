"""The ``about`` panel: which project the portal serves and which bricksmith runs it; proves the registry end to end."""

from __future__ import annotations

import platform
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.portal.panel import Panel, Summary

if TYPE_CHECKING:
    from collections.abc import Mapping

    from bricksmith.portal.panel import PortalContext, Read

PROJECT_FILE = "bricksmith.toml"


def _version() -> str:
    try:
        return version("bricksmith")
    except PackageNotFoundError:  # a source checkout run without installing
        return "unknown"


class About(Panel):
    """The project and the running bricksmith."""

    id = "about"
    title = "About"
    section = "support"
    of_portal = True
    order = 40
    icon = "info"
    screen = Path(__file__).parent.parent / "static" / "screens" / "about.js"
    source = PROJECT_FILE
    cli = "bricksmith portal panels --project {project}"

    def summary(self, ctx: PortalContext) -> Summary:
        """Report ``ok`` with the version and the project's directory name."""
        configured = (ctx.project / PROJECT_FILE).is_file()
        text = f"bricksmith {_version()} · {ctx.project.name}" + ("" if configured else f" (no {PROJECT_FILE})")
        return Summary("ok", text=text, source=self.source)

    def reads(self) -> Mapping[str, Read]:
        """One read, ``info``."""
        return {"info": self.info}

    @staticmethod
    def info(ctx: PortalContext, _query: Mapping[str, str]) -> dict[str, Any]:
        """Return the project, the bricksmith and Python versions and whether the project file exists."""
        return {
            "project": ctx.project.name,
            "path": str(ctx.project),
            "configured": (ctx.project / PROJECT_FILE).is_file(),
            "version": _version(),
            "python": platform.python_version(),
        }


PANEL = About()
