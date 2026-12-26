"""The panel contract of the portal: what a screen declares, how it summarizes its front and what waits for a person.

A panel is a plain Python object, testable without a web framework. It declares its identity (``id``, ``title``,
``section``, ``order``), its screen module, its data source and the CLI command equivalent to its screen; it answers
:meth:`Panel.summary` (one :class:`Summary`), :meth:`Panel.inbox` (the :class:`InboxItem` waiting for someone) and the
named reads of :meth:`Panel.reads`, which the server mounts under ``/api/panels/<id>/<read>``, and the named
:class:`Action` of :meth:`Panel.writes`, mounted under ``POST /api/panels/<id>/<write>`` with the minimum role each
declares. A write refuses by raising :class:`bricksmith.app.guards.Refused` with its status. A panel that cannot
work in this project (a missing extra, profile or warehouse) says why through :meth:`Panel.available`; the registry
then reports it ``unknown`` and *not set up* with that reason instead of calling it, and it does not count in the state
of the whole portal (:func:`aggregate`). A panel that needs no configuration (Runs, Sessions) sets ``unset`` itself when
it read everything and found nothing of this project. A reason that is a :class:`WrongSetting` is a panel somebody did
set up: it stays not known.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any

from bricksmith.portal.answers import Answers

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping
    from pathlib import Path

    from bricksmith.app.guards import ASGIApp
    from bricksmith.portal.config import PortalConfig
    from bricksmith.portal.server import Portal

#: The states of a summary, lightest first: the aggregate of many panels is the heaviest of them.
STATES = ("ok", "unknown", "running", "attention", "critical")
#: The sections of the navigation, in the order the shell shows them.
SECTIONS = ("overview", "work", "development", "engineering", "data", "bi", "ai", "mlops", "support")
_WEIGHT = {state: weight for weight, state in enumerate(STATES)}

#: The ``kind`` of an :class:`InboxItem` that says something was not read; nobody can act on it.
NOT_READ = "unread"

type Read = Callable[["PortalContext", Mapping[str, str]], Any]
type Run = Callable[["PortalContext", Mapping[str, Any]], Any]


def heaviest(states: list[str]) -> str:
    """Return the heaviest of ``states`` (``ok`` when there is none)."""
    return max(states, key=_WEIGHT.__getitem__, default="ok")


def weight(state: str) -> int:
    """Return the weight of ``state`` in :data:`STATES` (an unknown word weighs as ``unknown``)."""
    return _WEIGHT.get(state, _WEIGHT["unknown"])


@dataclass(frozen=True)
class Summary:
    """One panel's state: the word, how many items wait for a person, one line of text and where it came from.

    ``waiting`` counts what a person can act on: a notice about something not read (:data:`NOT_READ`) is not one.
    """

    state: str
    waiting: int = 0
    text: str = ""
    source: str = ""
    reason: str = ""
    #: The panel was asked and could not answer, so what waits in it is not known (``waiting`` is not a zero).
    unread: bool = False
    #: Something that may hold more items was not read: ``waiting`` is a floor, and none counted is not "none waits".
    partial: bool = False
    #: The panel is not set up in this project, or it needs no configuration and found nothing of this project: it says
    #: nothing of the state of the whole.
    unset: bool = False

    def __post_init__(self) -> None:
        """Refuse a state outside :data:`STATES` and a negative count."""
        if self.state not in STATES:
            msg = f"summary state must be one of {', '.join(STATES)}, not {self.state!r}"
            raise ValueError(msg)
        if self.waiting < 0:
            msg = "summary waiting must be zero or more"
            raise ValueError(msg)

    def payload(self) -> dict[str, Any]:
        """Return the summary as JSON-able fields."""
        return asdict(self)


@dataclass(frozen=True)
class InboxItem:
    """One thing waiting for a person: its panel, a stable id, a title, the state and where the shell opens it.

    One whose ``kind`` is :data:`NOT_READ` is instead a notice that something was not read: it is listed, marked as
    not read, and out of every count of what waits.

    ``role`` is the least access role able to act on it (``viewer``, ``operator`` or ``approver``) and ``action`` the
    primary action the home screen offers, ``{"label", "write", "body"}`` naming one of the panel's writes; both are
    optional, and the write itself still enforces its own role.
    """

    panel: str
    id: str
    title: str
    state: str = "attention"
    href: str = ""
    since: str = ""
    kind: str = ""
    role: str = "viewer"
    action: Mapping[str, Any] = field(default_factory=dict)

    def payload(self) -> dict[str, Any]:
        """Return the item as JSON-able fields."""
        return asdict(self)


@dataclass(frozen=True)
class PortalContext:
    """What a panel may read about the request: the project root, the portal settings and who is asking."""

    project: Path
    config: PortalConfig
    identity: str = ""
    role: str | None = None
    #: ``read_only``: the portal refuses writes. ``fresh``: a person asked to read again, so skip the panel's own cache.
    #: ``for_model``: the answer goes to a language model, so a panel leaves out what only a person may read.
    #: ``press``: the id of that press, the same on every read it caused, so a panel acts once on one press.
    extras: Mapping[str, Any] = field(default_factory=dict)
    #: The caller's own workspace token under a Databricks App (never shown, never logged); ``None`` locally.
    token: str | None = field(default=None, repr=False)
    #: The last answer of each panel that keeps one, for Home: it shows them and asks no source.
    answers: Answers = field(default_factory=Answers, repr=False, compare=False)


class Partial(dict[str, Any]):
    """The answer of a read that misses a part its source did not give: shown, and never held by the read cache."""


@dataclass(frozen=True)
class Action:
    """One named write of a panel: what runs on the JSON body and the least role (``operator`` or ``approver``)."""

    run: Run
    role: str = "operator"

    def __post_init__(self) -> None:
        """Refuse a role a write cannot ask for."""
        if self.role not in ("operator", "approver"):
            msg = f"a write's role must be operator or approver, not {self.role!r}"
            raise ValueError(msg)


@dataclass(frozen=True)
class Link:
    """One entry of the navigation: a view of the panel, its title and its icon (a name of the kit's ``ICONS``).

    ``view`` is the route's second segment, empty for the panel's default view. A ``create`` link is the outlined
    button that starts something new; the shell hides it when the portal is read-only.
    """

    view: str
    title: str
    icon: str = ""
    create: bool = False

    def payload(self) -> dict[str, Any]:
        """Return the link as JSON-able fields."""
        return asdict(self)


class WrongSetting(str):
    """The reason of :meth:`Panel.available` when what is declared for the panel is wrong.

    Somebody set the panel up and it cannot answer, so it is not known, like a read that failed, and never *not set up*.
    """

    __slots__ = ()


class Panel:
    """A screen of the portal. Subclass it, set the class attributes and override what the panel answers."""

    id: str = ""
    title: str = ""
    section: str = "overview"
    order: int = 100
    #: The panel's icon in the navigation, a name of the kit's ``ICONS`` (an unknown or empty name draws the default).
    icon: str = ""
    #: The panel's entries in the navigation, in order; empty means one entry with the panel's own title and icon.
    links: tuple[Link, ...] = ()
    #: The screen module served at ``/screens/<id>.js`` (a path on disk, inside the panel's own package).
    screen: Path | None = None
    #: Where the panel's data comes from, shown on every screen.
    source: str = ""
    #: The CLI command equivalent to the screen, shown on every screen; ``{project}`` is the project directory.
    cli: str = ""
    #: A screen of the portal itself (Home, Help): it is always there, so alone it never makes a project "set up".
    of_portal: bool = False

    def available(self, ctx: PortalContext) -> str | None:  # noqa: ARG002 - the context a subclass reads
        """Return why the panel cannot work in this project, or ``None`` when it can."""
        return None

    def summary(self, ctx: PortalContext) -> Summary:  # noqa: ARG002 - the context a subclass reads
        """Return the panel's state for the overview and the tray."""
        return Summary("ok", source=self.source)

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:  # noqa: ARG002 - the context a subclass reads
        """Return the items waiting for a person; raise when they cannot be read (an empty list says none waits)."""
        return []

    def renew(self, ctx: PortalContext) -> None:
        """Drop what the panel keeps between reads: a person asked to read again. It must be quick and read nothing.

        The exception is Costs, which keeps its billing figures here: only a press on its own screen renews them.
        """

    def reads(self) -> Mapping[str, Read]:
        """Return the named reads the server mounts under ``/api/panels/<id>/<name>``."""
        return {}

    def writes(self) -> Mapping[str, Action]:
        """Return the named writes the server mounts under ``POST /api/panels/<id>/<name>``."""
        return {}

    def mount(self, portal: Portal) -> tuple[str, ASGIApp] | None:  # noqa: ARG002 - the portal a subclass reads
        """Return ``(path, ASGI app)`` to mount behind the portal's session, guards and read-only check, or ``None``.

        For a panel whose API is an existing application (the monitoring routes): the server mounts it once per path,
        so two panels may return the same path and app. The app does its own role checks and audit.
        """
        return None

    def describe(self, ctx: PortalContext) -> dict[str, Any]:
        """Return the panel's declaration for ``/api/panels``."""
        return {
            "id": self.id,
            "title": self.title,
            "section": self.section,
            "order": self.order,
            "icon": self.icon,
            "links": [link.payload() for link in self.links or (Link("", self.title, self.icon),)],
            "source": self.source,
            "cli": self.cli.format(project=ctx.project),
            "reads": sorted(self.reads()),
            "writes": sorted(self.writes()),
            "screen": f"/screens/{self.id}.js" if self.screen else "",
            "of_portal": self.of_portal,
        }


def aggregate(panels: Iterable[Panel], found: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """Return what the tray reads from each panel's summary payload, by id in ``found``.

    ``state`` is the heaviest state of the panels that were asked, ``waiting`` the items in all, ``set_up`` how many
    panels of the project are set up and ``panels`` one row each. With none set up the state is never ``ok``.
    """
    every = [(p, {"id": p.id, "title": p.title, **found[p.id]}) for p in panels]
    set_up = sum(not p.of_portal and not row["unset"] for p, row in every)
    state = heaviest([row["state"] for _, row in every if not row["unset"]])
    return {
        "state": "unknown" if state == "ok" and not set_up else state,
        "waiting": sum(row["waiting"] for _, row in every),
        "set_up": set_up,
        "panels": [row for _, row in every],
    }


def check(panel: object) -> str | None:
    """Return why ``panel`` breaks the contract, or ``None`` when it keeps it."""
    if not isinstance(panel, Panel):
        return f"{type(panel).__name__} is not a bricksmith.portal.panel.Panel"
    if not panel.id or not panel.id.replace("-", "").isalnum() or panel.id != panel.id.lower():
        return f"panel id {panel.id!r} must be lower-case letters, digits and dashes"
    if not panel.title:
        return f"panel {panel.id} has no title"
    if panel.section not in SECTIONS:
        return f"panel {panel.id}: section must be one of {', '.join(SECTIONS)}, not {panel.section!r}"
    return None


__all__ = [
    "SECTIONS", "STATES", "Action", "InboxItem", "Link", "Panel", "PortalContext", "Read", "Run", "Summary",
    "WrongSetting", "aggregate", "check", "heaviest", "weight",
]  # fmt: skip
