"""The optional semantic model refresh provider protocol: list models, read refresh history and trigger a refresh.

A provider is any object with these three methods; Power BI ships in :mod:`bricksmith.portal.bi.powerbi`. A refresh
already running is :class:`AlreadyRunning` (a warning to the user, not a failure); every other provider failure is
:class:`SemanticError`, whose message never carries a credential.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Protocol


class SemanticError(RuntimeError):
    """The provider could not answer; the message names the step and status, never a credential."""


class AlreadyRunning(Exception):  # noqa: N818 - a signal the user reads as a warning
    """A refresh of the model is already running."""


@dataclass(frozen=True)
class Model:
    """One semantic model the project declared."""

    id: str
    name: str


@dataclass(frozen=True)
class Refresh:
    """One refresh of a model; ``status`` is ``completed``, ``failed``, ``running`` or the provider's own word."""

    status: str
    started: str = ""
    ended: str = ""
    kind: str = ""
    error: str = ""

    def payload(self) -> dict[str, Any]:
        """Return the refresh as JSON-able fields."""
        return asdict(self)


class SemanticModelRefresh(Protocol):
    """What the BI panel asks of a semantic model provider."""

    name: str

    def models(self) -> list[Model]:
        """Return the declared models."""
        ...

    def history(self, model: str, top: int = 10) -> list[Refresh]:
        """Return the newest ``top`` refreshes of ``model``, newest first."""
        ...

    def trigger(self, model: str) -> None:
        """Ask for a refresh of ``model``; raise :class:`AlreadyRunning` when one is running."""
        ...


__all__ = ["AlreadyRunning", "Model", "Refresh", "SemanticError", "SemanticModelRefresh"]
