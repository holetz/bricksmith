"""Who is calling the monitoring app, what they may do and the audit line of every decision.

The identity of a request is the forwarded email and nothing else: a field of the body never names the author. Roles
(``viewer`` < ``operator`` < ``approver``) are mapped to workspace groups; the groups of a caller come from the caller's
own token. Unity Catalog grants stay the floor under the roles: a statement the warehouse refuses for missing
privileges is answered ``403``. With no role mapping the role gate is off and only the grants decide.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from bricksmith.app.guards import Refused
from bricksmith.errors import UsageError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

ROLES = ("viewer", "operator", "approver")
_RANK = {role: rank for rank, role in enumerate(ROLES, start=1)}
_DENIED = (
    "permission_denied",
    "insufficient_permissions",
    "insufficient privileges",
    "does not have",
    "user does not have permission",
)
AUDIT = logging.getLogger("bricksmith.app.audit")

type GroupsFor = Callable[[str | None], Iterable[str]]


@dataclass(frozen=True)
class Identity:
    """The caller of a request: the forwarded email and the role their groups earn (``None`` when roles are off)."""

    email: str
    role: str | None = None
    #: The person's display name, when who answered for the identity gave one; never an e-mail or a login.
    name: str = ""


class Groups(list[str]):
    """The groups of a caller, with the display name that the same answer of the workspace carries."""

    def __init__(self, names: Iterable[str] = (), *, display_name: str = "") -> None:
        """Keep the group names and the display name."""
        super().__init__(names)
        self.display_name = display_name


def shown_name(name: str | None, *logins: str) -> str:
    """Return ``name`` when it is a person's name, else ``""``: an e-mail, or one of ``logins``, is none."""
    text = " ".join((name or "").split())
    known = {part.casefold() for login in logins for part in (login, login.partition("@")[0])}
    return "" if "@" in text or text.casefold() in known else text


def parse_role_groups(items: Iterable[str]) -> dict[str, tuple[str, ...]]:
    """Parse ``role=group[,group]`` options into ``{role: groups}``; an unknown role or a bare value is refused."""
    mapping: dict[str, list[str]] = {}
    for item in items:
        role, _, groups = item.partition("=")
        role = role.strip()
        names = [g.strip() for g in groups.split(",") if g.strip()]
        if role not in _RANK or not names:
            msg = f"--role-group must be <{'|'.join(ROLES)}>=<group>[,<group>], not {item!r}"
            raise UsageError(msg)
        mapping.setdefault(role, []).extend(names)
    return {role: tuple(names) for role, names in mapping.items()}


class Access:
    """Resolve the identity of a request and authorize it; ``role_groups`` empty turns the role gate off."""

    def __init__(
        self,
        role_groups: dict[str, tuple[str, ...]] | None = None,
        *,
        groups_for: GroupsFor | None = None,
        local_author: str | None = None,
    ) -> None:
        """Bind the role map, how a caller's groups are read and the fixed author of a local run."""
        self.role_groups = {role: frozenset(groups) for role, groups in (role_groups or {}).items()}
        self.groups_for = groups_for
        self.local_author = local_author

    @property
    def roles_on(self) -> bool:
        """Whether a role is required (a mapping was declared)."""
        return bool(self.role_groups)

    def identity(self, email: str | None, token: str | None, *, on_behalf_of: bool) -> Identity:
        """Return the caller. The email is the forwarded one (the local author only without on-behalf-of)."""
        who = email or (None if on_behalf_of else self.local_author)
        if not who:
            msg = "missing: author (no forwarded identity in x-forwarded-email; a local run sets --author)"
            raise Refused(401 if on_behalf_of else 400, msg)
        if not self.roles_on:
            return Identity(who)
        if self.groups_for is None:
            msg = "roles are mapped to groups but the app cannot read the caller's groups"
            raise Refused(403, msg)
        try:
            found = self.groups_for(token)
            groups = {g.lower() for g in found}
        except Exception:  # noqa: BLE001 - a failed lookup is a refusal, never a grant
            msg = "the caller's groups could not be read (does the token carry the iam scope?)"
            raise Refused(403, msg) from None
        earned = [r for r, names in self.role_groups.items() if groups & {n.lower() for n in names}]
        best = max(earned, key=_RANK.__getitem__, default=None)
        if best is None:
            msg = f"{who} is in no group mapped to a role of this app"
            raise Refused(403, msg)
        return Identity(who, best, shown_name(getattr(found, "display_name", ""), who))


def require(identity: Identity, role: str) -> None:
    """Refuse with ``403`` unless the caller's role is at least ``role`` (always true when roles are off)."""
    if identity.role is not None and _RANK[identity.role] < _RANK[role]:
        msg = f"{identity.email} has role {identity.role}; this needs {role}"
        raise Refused(403, msg)


def permission_denied(message: str) -> bool:
    """Whether a statement's error text says the caller lacks a Unity Catalog privilege."""
    lowered = message.lower()
    return any(marker in lowered for marker in _DENIED)


def audit(identity: Identity | None, route: str, outcome: str) -> None:
    """Log one audit line: who, with which role, on which route, and what came of it."""
    who = identity.email if identity else "-"
    AUDIT.info("user=%s role=%s route=%s outcome=%s", who, (identity.role if identity else None) or "-", route, outcome)


__all__ = [
    "AUDIT", "ROLES", "Access", "Groups", "Identity", "audit", "parse_role_groups", "permission_denied", "require",
    "shown_name",
]  # fmt: skip
