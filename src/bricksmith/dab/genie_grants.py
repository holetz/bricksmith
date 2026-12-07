"""Check that the consumers a Genie space declares hold the grants its answers need.

Genie answers with the asking identity's own Unity Catalog permissions, so a consumer (a declared principal at
``CAN_RUN`` or above) needs ``USE_CATALOG`` and ``USE_SCHEMA`` on the parents of every source, ``SELECT`` on each
table and metric view, ``EXECUTE`` on each SQL function and ``CAN_USE`` on the space's warehouse. :func:`check_grants`
asks a read-only :class:`Grants` port and returns one :class:`GrantFinding` per missing grant with a stable code. It
never grants anything. :class:`SdkGrants` adapts a Databricks ``WorkspaceClient``; tests use an in-memory fake.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any, Final, Protocol

from bricksmith.dab.genie_preflight import named_objects

if TYPE_CHECKING:
    from collections.abc import Sequence

    from bricksmith.context import ExecutionContext
    from bricksmith.dab.model import GeniePermission, GenieSpaceResource

#: Stable finding codes, by the privilege that is missing.
CODES: Final = {
    "USE_CATALOG": "genie-grant-use-catalog",
    "USE_SCHEMA": "genie-grant-use-schema",
    "SELECT": "genie-grant-select",
    "EXECUTE": "genie-grant-execute",
    "CAN_USE": "genie-grant-warehouse",
}
#: Warehouse levels that include running queries on it.
WAREHOUSE_LEVELS: Final = frozenset({"CAN_USE", "CAN_MONITOR", "CAN_MANAGE", "IS_OWNER"})
#: The workspace group every user belongs to; a warehouse level granted to it reaches user and group consumers.
ALL_USERS: Final = "users"


class Grants(Protocol):
    """What the grants check needs from a workspace; ``None`` means the caller may not read the answer."""

    def privileges(self, securable_type: str, name: str, principal: str) -> frozenset[str] | None:
        """Return the effective Unity Catalog privileges ``principal`` holds on a securable, inherited ones included."""
        ...

    def warehouse_levels(self, warehouse_id: str, principal: str, identity: str) -> frozenset[str] | None:
        """Return the permission levels ``principal`` (of kind ``identity``) holds on the warehouse."""
        ...


@dataclass(frozen=True)
class GrantFinding:
    """One grant a consumer lacks."""

    code: str
    space: str
    principal: str
    identity: str
    securable_type: str
    securable: str
    privilege: str

    def to_dict(self) -> dict[str, Any]:
        """Return the finding as JSON-able fields."""
        return asdict(self)

    def text(self) -> str:
        """Return the finding as one line."""
        return (
            f"  {self.code}: {self.identity} {self.principal} lacks {self.privilege} "
            f"on {self.securable_type} {self.securable}"
        )


@dataclass(frozen=True)
class Unchecked:
    """A securable whose grants could not be read for a principal, and why."""

    space: str
    principal: str
    securable_type: str
    securable: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        """Return the entry as JSON-able fields."""
        return asdict(self)

    def text(self) -> str:
        """Return the entry as one line."""
        return f"  unchecked {self.securable_type} {self.securable} for {self.principal}: {self.reason}"


@dataclass(frozen=True)
class SpaceGrants:
    """The grants check of one space: its declared principals, the missing grants and what could not be read."""

    key: str
    title: str
    principals: tuple[GeniePermission, ...]
    findings: tuple[GrantFinding, ...] = ()
    unchecked: tuple[Unchecked, ...] = ()

    @property
    def consumers(self) -> tuple[GeniePermission, ...]:
        """The declared principals that ask the space questions."""
        return tuple(item for item in self.principals if item.consumer)

    def to_dict(self) -> dict[str, Any]:
        """Return the check as JSON-able fields."""
        return {
            "findings": [item.to_dict() for item in self.findings],
            "key": self.key,
            "principals": [
                {
                    "api_caller": item.api_caller,
                    "consumer": item.consumer,
                    "identity": item.identity,
                    "level": item.level,
                    "principal": item.principal,
                }
                for item in self.principals
            ],
            "title": self.title,
            "unchecked": [item.to_dict() for item in self.unchecked],
        }

    def text(self) -> str:
        """Return the check as lines."""
        state = "MISSING GRANTS" if self.findings else "ok"
        if not self.consumers:
            state = "no consumer declared"
        lines = [f"genie_space {self.key} ({self.title!r}): {state}"]
        for item in self.principals:
            caller = ", api caller" if item.api_caller else ""
            lines.append(f"  {item.identity} {item.principal}: {item.level}{caller}")
        lines += [item.text() for item in self.findings]
        lines += [item.text() for item in self.unchecked]
        return "\n".join(lines)


def _needs(space: GenieSpaceResource) -> list[tuple[str, str, str]]:
    """Return ``(securable type, name, privilege)`` for every grant a consumer of ``space`` needs, warehouse last."""
    tables, functions = named_objects(space)
    needs: dict[tuple[str, str, str], None] = {}
    for name in (*tables, *functions):
        parts = name.split(".")
        if len(parts) >= 3:  # noqa: PLR2004 - catalog.schema.name
            needs[("catalog", parts[0], "USE_CATALOG")] = None
            needs[("schema", f"{parts[0]}.{parts[1]}", "USE_SCHEMA")] = None
    needs.update(dict.fromkeys(("table", name, "SELECT") for name in tables))
    needs.update(dict.fromkeys(("function", name, "EXECUTE") for name in functions))
    needs[("warehouse", space.warehouse_id, "CAN_USE")] = None
    return list(needs)


def _holds(privilege: str, held: frozenset[str]) -> bool:
    if privilege == "CAN_USE":
        return bool(held & WAREHOUSE_LEVELS)
    return privilege in held or "ALL_PRIVILEGES" in held


class _Reader:
    """Asks the port once per principal and securable."""

    def __init__(self, grants: Grants) -> None:
        self.grants = grants
        self.answers: dict[tuple[str, str, str], frozenset[str] | None] = {}

    def held(self, securable_type: str, securable: str, person: GeniePermission) -> frozenset[str] | None:
        asked = (securable_type, securable, person.principal)
        if asked not in self.answers:
            if securable_type == "warehouse":
                self.answers[asked] = self.grants.warehouse_levels(securable, person.principal, person.identity)
            else:
                self.answers[asked] = self.grants.privileges(securable_type, securable, person.principal)
        return self.answers[asked]


def check_grants(spaces: Sequence[GenieSpaceResource], grants: Grants) -> list[SpaceGrants]:
    """Check every consumer of every space; each principal and securable is asked once. Nothing is written."""
    reader = _Reader(grants)
    checks: list[SpaceGrants] = []
    for space in spaces:
        needs = _needs(space)
        findings: list[GrantFinding] = []
        unchecked: list[Unchecked] = []
        for person in (item for item in space.permissions if item.consumer):
            for securable_type, securable, privilege in needs:
                held = None if "${" in securable else reader.held(securable_type, securable, person)
                if held is None:
                    reason = "bundle variable" if "${" in securable else "grants not readable"
                    unchecked.append(Unchecked(space.key, person.principal, securable_type, securable, reason))
                elif not _holds(privilege, held):
                    code = CODES[privilege]
                    found = (code, space.key, person.principal, person.identity, securable_type, securable, privilege)
                    findings.append(GrantFinding(*found))
        checks.append(SpaceGrants(space.key, space.title, space.permissions, tuple(findings), tuple(unchecked)))
    return checks


def _value(raw: object, name: str) -> Any:  # noqa: ANN401 - SDK objects or mappings
    return raw.get(name) if isinstance(raw, dict) else getattr(raw, name, None)


def _name(raw: object) -> str:
    """Return an SDK enum's value, or the string itself."""
    return str(getattr(raw, "value", raw))


class SdkGrants:
    """:class:`Grants` over a Databricks SDK ``WorkspaceClient``; a permission-denied read is ``None``."""

    def __init__(self, client: Any) -> None:  # noqa: ANN401 - a WorkspaceClient or a fake
        """Wrap ``client``."""
        self.client = client

    @staticmethod
    def _denied(error: Exception) -> bool:
        names = {cls.__name__ for cls in type(error).__mro__}
        return bool(names & {"PermissionDenied", "Unauthenticated"})

    def privileges(self, securable_type: str, name: str, principal: str) -> frozenset[str] | None:
        """Read ``grants.get_effective`` page by page; every returned assignment counts (groups included)."""
        found: set[str] = set()
        token: str | None = None
        try:
            while True:
                page = self.client.grants.get_effective(
                    securable_type=securable_type, full_name=name, principal=principal, max_results=0, page_token=token
                )
                for assignment in _value(page, "privilege_assignments") or ():
                    found.update(_name(_value(item, "privilege")) for item in _value(assignment, "privileges") or ())
                token = _value(page, "next_page_token")
                if not token:
                    return frozenset(found)
        except Exception as error:
            if self._denied(error):
                return None
            raise

    def warehouse_levels(self, warehouse_id: str, principal: str, identity: str) -> frozenset[str] | None:
        """Read the warehouse ACL: the principal's own entry, plus the ``users`` group for users and groups."""
        try:
            found = self.client.permissions.get(request_object_type="warehouses", request_object_id=warehouse_id)
        except Exception as error:
            if self._denied(error):
                return None
            raise
        wanted = {(f"{identity}_name", principal)}
        if identity in {"user", "group"}:
            wanted.add(("group_name", ALL_USERS))
        levels: set[str] = set()
        for entry in _value(found, "access_control_list") or ():
            if any(_value(entry, key) == value for key, value in wanted):
                levels.update(
                    _name(_value(item, "permission_level")) for item in _value(entry, "all_permissions") or ()
                )
        return frozenset(levels)


def connect(context: ExecutionContext) -> Grants:
    """Build the SDK-backed grants port for ``context`` (the ``sdk`` extra is imported here)."""
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integration loaded where used

    return SdkGrants(Clients(context).workspace())
