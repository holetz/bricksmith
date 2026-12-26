"""The panel contract of the portal: what a screen declares, how it summarizes its front and what waits for a person.

Ported from bricksmith (`src/bricksmith/portal/panel.py`). A panel is a plain Python object, testable without a
server. It declares its identity (`id`, `title`, `section`, `order`), its screen module, its data source and the CLI
command equivalent to its screen; it answers `Panel.summary` (one `Summary`), `Panel.inbox` (the `InboxItem` waiting
for someone) and the named reads of `Panel.reads`, which the server mounts under `GET /api/panels/<id>/<read>`, and
the named `Action` of `Panel.writes`, mounted under `POST /api/panels/<id>/<write>`. An action names the role-policy
action it is (`specs/roles.py`), which the server checks before running it. A write or a read refuses by raising
`Refused` with its status and code. A panel that cannot work in this project says why through `Panel.available`; the
shell then shows it `unknown` with that reason instead of calling it.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Mapping

#: The states of a summary, lightest first: the aggregate of many panels is the heaviest of them.
STATES = ("ok", "unknown", "running", "attention", "critical")
#: The sections of the navigation, in the order the shell shows them (Início, Trabalho, Configuração).
SECTIONS = ("overview", "work", "settings")
#: The role-policy actions a write may name (`quenching.specs.roles.ACTIONS`, repeated: this pillar
#: never imports `specs`).
ACTIONS = ("capture", "prioritize", "approve", "plan", "scope", "assign")
_WEIGHT = {state: weight for weight, state in enumerate(STATES)}

Read = Callable[["PortalContext", Mapping[str, str]], Any]
Run = Callable[["PortalContext", Mapping[str, Any]], Any]


class Refused(Exception):
    """A read or write that refuses: the HTTP status, the refusal code and the message the page shows.

    `extra` is merged into the error body (a `remedy`, the `plan` that replaces a stale one)."""

    def __init__(self, status: int, code: str, message: str, extra: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message
        self.extra = dict(extra or {})


def heaviest(states: list[str]) -> str:
    """The heaviest of `states` (`ok` when there is none)."""
    return max(states, key=weight, default="ok")


def weight(state: str) -> int:
    """The weight of `state` in `STATES` (an unknown word weighs as `unknown`)."""
    return _WEIGHT.get(state, _WEIGHT["unknown"])


@dataclass(frozen=True)
class Metric:
    """One number of the home screen: its label, the number as the panel read it, the words beside and under it, and
    where it came from. `bar` is `(state, count)` pairs drawn as one segmented bar; `waits` says a person is awaited."""

    label: str
    value: str
    unit: str = ""
    text: str = ""
    source: str = ""
    href: str = ""
    bar: tuple[tuple[str, int], ...] = ()
    waits: bool = False


@dataclass(frozen=True)
class Event:
    """One thing that happened in the store: when (ISO, UTC), what, on which item and the state it left."""

    at: str
    title: str
    text: str = ""
    href: str = ""
    state: str = "unknown"

    def payload(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Link:
    """One entry of the side navigation: the panel's view it opens ("" is the first), its title and its icon."""

    view: str
    title: str
    icon: str


@dataclass(frozen=True)
class Summary:
    """One panel's state: the word, how many items wait for a person, one line of text, where it came from and the
    numbers the home screen shows for it. `overlap` is how many of `waiting` another panel already counts: a sum
    over panels takes it off, the panel's own screen keeps them."""

    state: str
    waiting: int = 0
    text: str = ""
    source: str = ""
    reason: str = ""
    metrics: tuple[Metric, ...] = ()
    overlap: int = 0

    def __post_init__(self) -> None:
        if self.state not in STATES:
            raise ValueError(f"summary state must be one of {', '.join(STATES)}, not {self.state!r}")
        if self.waiting < 0:
            raise ValueError("summary waiting must be zero or more")

    def payload(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class InboxItem:
    """One thing waiting for a person: its panel, a stable id, a title, a line of `text`, the state and where the
    shell opens it.

    `action` is the primary action the home screen offers, `{"label", "write", "body"}` naming one of the
    panel's writes; the write itself still passes the role policy.
    """

    panel: str
    id: str
    title: str
    state: str = "attention"
    href: str = ""
    since: str = ""
    kind: str = ""
    text: str = ""
    action: Mapping[str, Any] = field(default_factory=dict)

    def payload(self) -> dict[str, Any]:
        return {**asdict(self), "action": dict(self.action)}


@dataclass(frozen=True)
class PortalContext:
    """What a panel may read about the request: the project root, its store and whether writes are off."""

    root: str
    project: str
    store: Any = None
    read_only: bool = False
    extras: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Action:
    """One named write of a panel: what runs on the JSON body and the role-policy action it is.

    An empty `action` is a write the role policy does not cover (configuration, deploy): the token, the Origin and
    `--read-only` still guard it.

    `also` names the further actions the write itself checks, so the reads can say the person may not (`denied`)."""

    run: Run
    action: str = "capture"
    also: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for extra in self.also:
            if extra not in ACTIONS:
                raise ValueError(f"a write's further action must be one of {', '.join(ACTIONS)}, not {extra!r}")
        if self.action and self.action not in ACTIONS:
            raise ValueError(f"a write's action must be empty or one of {', '.join(ACTIONS)}, not {self.action!r}")


class Panel:
    """A screen of the portal. Subclass it, set the class attributes and override what the panel answers."""

    id: str = ""
    title: str = ""
    section: str = "overview"
    order: int = 100
    #: The screen module, served at `/screens/<id>.js` from `assets/portal/shell/screens/`.
    screen: bool = False
    #: Where the panel's data comes from, shown on every screen.
    source: str = ""
    #: The CLI command equivalent to the screen, shown on every screen.
    cli: str = ""
    #: The name of the panel's icon in the shell's set (`js/kit.js` `ICONS`).
    icon: str = "panel"
    #: The entries of the side navigation; empty is one entry with the panel's own title and icon.
    links: tuple[Link, ...] = ()

    def available(self, ctx: PortalContext) -> str | None:  # noqa: ARG002 — the context a subclass reads
        """Why the panel cannot work in this project, or None when it can."""
        return None

    def summary(self, ctx: PortalContext) -> Summary:  # noqa: ARG002
        return Summary("ok", source=self.source)

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:  # noqa: ARG002
        return []

    def today(self, ctx: PortalContext) -> list[Event]:  # noqa: ARG002
        """What happened in the panel's front today, for the home screen."""
        return []

    def reads(self) -> Mapping[str, Read]:
        """The named reads the server mounts under `/api/panels/<id>/<name>`."""
        return {}

    def writes(self) -> Mapping[str, Action]:
        """The named writes the server mounts under `POST /api/panels/<id>/<name>`."""
        return {}

    def describe(self) -> dict[str, Any]:
        """The panel's declaration for `/api/shell`."""
        return {
            "id": self.id,
            "title": self.title,
            "section": self.section,
            "order": self.order,
            "source": self.source,
            "cli": self.cli,
            "links": [asdict(link) for link in self.links or (Link("", self.title, self.icon),)],
            "reads": sorted(self.reads()),
            "writes": sorted(self.writes()),
            "screen": f"/screens/{self.id}.js" if self.screen else "",
        }


def check(panel: object) -> str | None:
    """Why `panel` breaks the contract, or None when it keeps it."""
    if not isinstance(panel, Panel):
        return f"{type(panel).__name__} is not a quenching.portal.panel.Panel"
    if not panel.id or not panel.id.replace("-", "").isalnum() or panel.id != panel.id.lower():
        return f"panel id {panel.id!r} must be lower-case letters, digits and dashes"
    if not panel.title:
        return f"panel {panel.id} has no title"
    if panel.section not in SECTIONS:
        return f"panel {panel.id}: section must be one of {', '.join(SECTIONS)}, not {panel.section!r}"
    return None


__all__ = [
    "ACTIONS", "SECTIONS", "STATES", "Action", "Event", "InboxItem", "Link", "Metric", "Panel", "PortalContext",
    "Read", "Refused", "Run", "Summary", "check", "heaviest", "weight",
]
