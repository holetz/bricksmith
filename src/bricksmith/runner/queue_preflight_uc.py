"""The Unity Catalog side of the queue preflight: the connection behind an external read, and the run identity on it.

An external read named ``catalog.schema.table`` goes through a connection when its catalog is a foreign catalog
(``catalogs.get(...).connection_name``). The run identity (``current_user.me()``) may use that connection when it owns
it or when ``grants.get_effective`` gives it ``USE_CONNECTION`` or ``ALL_PRIVILEGES`` (directly or through a group).
Grants are only read. The Databricks SDK (extra ``sdk``) is imported only by :func:`connect`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from bricksmith.ops.redact import redact_text
from bricksmith.runner.queue_preflight import Access

if TYPE_CHECKING:
    from bricksmith.context import ExecutionContext

#: The privileges that let an identity use a connection.
USE = frozenset({"USE_CONNECTION", "ALL_PRIVILEGES"})
_REFUSED = frozenset({"PermissionDenied", "Unauthenticated", "NotFound", "ResourceDoesNotExist"})


def _value(raw: object, name: str) -> Any:  # noqa: ANN401 - SDK objects or mappings
    return raw.get(name) if isinstance(raw, dict) else getattr(raw, name, None)


def _name(raw: object) -> str:
    return str(getattr(raw, "value", raw))


def _refused(error: Exception) -> bool:
    return bool({cls.__name__ for cls in type(error).__mro__} & _REFUSED)


def _cause(error: Exception) -> str:
    return f"{type(error).__name__}: {redact_text(str(error))}"


class UnityCatalogConnectionAccess:
    """:class:`~bricksmith.runner.queue_preflight.ConnectionAccess` over a Databricks SDK ``WorkspaceClient``."""

    def __init__(self, client: Any) -> None:  # noqa: ANN401 - a WorkspaceClient or a fake
        """Wrap ``client``; the identity and each catalog are read once."""
        self.client = client
        self._identity: str | None = None
        self._catalogs: dict[str, str | None] = {}

    @property
    def identity(self) -> str:
        """Return the run identity's name (a user name or a service principal's application id)."""
        if self._identity is None:
            self._identity = str(_value(self.client.current_user.me(), "user_name") or "")
        return self._identity

    def connection_for(self, physical: str) -> str | None:
        """Return the connection of the foreign catalog ``physical`` lives in, or ``None``.

        A name without a catalog part, a catalog that is not foreign, and a catalog the identity cannot read or that
        does not exist use no connection here.
        """
        catalog, dot, _ = physical.partition(".")
        if not dot:
            return None
        if catalog not in self._catalogs:
            try:
                found = _value(self.client.catalogs.get(catalog), "connection_name")
            except Exception as error:
                if not _refused(error):
                    raise
                found = None
            self._catalogs[catalog] = str(found) if found else None
        return self._catalogs[catalog]

    def check(self, connection: str) -> Access:
        """Return whether the run identity owns ``connection`` or holds ``USE_CONNECTION`` or ``ALL_PRIVILEGES``."""
        identity = self.identity
        try:
            owner = _value(self.client.connections.get(connection), "owner")
            if owner and owner == identity:
                return Access(allowed=True, identity=identity)
            privileges = self._privileges(connection, identity)
        except Exception as error:
            if not _refused(error):
                raise
            return Access(allowed=False, identity=identity, cause=_cause(error))
        if privileges & USE:
            return Access(allowed=True, identity=identity)
        held = ", ".join(sorted(privileges)) or "none"
        return Access(allowed=False, identity=identity, cause=f"needs USE_CONNECTION; holds {held}")

    def _privileges(self, connection: str, identity: str) -> frozenset[str]:
        found: set[str] = set()
        token: str | None = None
        while True:
            page = self.client.grants.get_effective(
                securable_type="connection", full_name=connection, principal=identity, max_results=0, page_token=token
            )
            for assignment in _value(page, "privilege_assignments") or ():
                found.update(_name(_value(item, "privilege")) for item in _value(assignment, "privileges") or ())
            token = _value(page, "next_page_token")
            if not token:
                return frozenset(found)


def connect(context: ExecutionContext) -> UnityCatalogConnectionAccess:
    """Build the connection access for ``context``'s workspace (the ``sdk`` extra is imported here)."""
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integration loaded where used

    return UnityCatalogConnectionAccess(Clients(context).workspace())
