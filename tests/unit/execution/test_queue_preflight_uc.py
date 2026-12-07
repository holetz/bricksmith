"""The Unity Catalog connection check of the queue preflight, over an SDK-shaped double."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from bricksmith.runner.queue_preflight import Access
from bricksmith.runner.queue_preflight_uc import UnityCatalogConnectionAccess

ME = "runner@example.test"


class PermissionDenied(Exception):  # noqa: N818 - the SDK's class name
    pass


class NotFound(Exception):  # noqa: N818 - the SDK's class name
    pass


def page(*privileges: str, after: str | None = None) -> dict[str, Any]:
    return {
        "privilege_assignments": [{"principal": ME, "privileges": [{"privilege": p} for p in privileges]}],
        "next_page_token": after,
    }


class Client:
    """A WorkspaceClient double: foreign catalog ``fed`` uses connection ``crm``; ``main`` is a managed catalog."""

    def __init__(
        self, *, owner: str = "admin", pages: list[dict[str, Any]] | None = None, error: Exception | None = None
    ) -> None:
        self.calls: list[tuple[str, object]] = []
        self.owner = owner
        self.pages = pages if pages is not None else [page("USE_CONNECTION")]
        self.error = error
        self.current_user = SimpleNamespace(me=lambda: SimpleNamespace(user_name=ME))
        self.catalogs = SimpleNamespace(get=self._catalog)
        self.connections = SimpleNamespace(get=self._connection)
        self.grants = SimpleNamespace(get_effective=self._effective)

    def _catalog(self, name: str) -> SimpleNamespace:
        self.calls.append(("catalog", name))
        if name == "hidden":
            msg = "no USE_CATALOG"
            raise PermissionDenied(msg)
        if name == "broken":
            msg = "server error"
            raise RuntimeError(msg)
        return SimpleNamespace(name=name, connection_name="crm" if name == "fed" else None)

    def _connection(self, name: str) -> SimpleNamespace:
        self.calls.append(("connection", name))
        if self.error is not None:
            raise self.error
        return SimpleNamespace(name=name, owner=self.owner)

    def _effective(self, **kwargs: Any) -> dict[str, Any]:  # noqa: ANN401
        self.calls.append(("effective", kwargs))
        assert kwargs["securable_type"] == "connection"
        assert kwargs["principal"] == ME
        return self.pages.pop(0)


def test_a_foreign_catalog_maps_to_its_connection_once() -> None:
    client = Client()
    access = UnityCatalogConnectionAccess(client)
    assert access.connection_for("fed.raw.orders") == "crm"
    assert access.connection_for("fed.raw.clients") == "crm"
    assert access.connection_for("main.sales.orders") is None
    assert access.connection_for("files_drop") is None
    assert access.connection_for("hidden.a.b") is None
    assert client.calls == [("catalog", "fed"), ("catalog", "main"), ("catalog", "hidden")]


def test_an_unexpected_catalog_error_is_raised() -> None:
    with pytest.raises(RuntimeError, match="server error"):
        UnityCatalogConnectionAccess(Client()).connection_for("broken.a.b")


def test_use_connection_or_all_privileges_through_any_page_allows() -> None:
    assert UnityCatalogConnectionAccess(Client()).check("crm") == Access(allowed=True, identity=ME)
    pages = [page("USE_SCHEMA", after="next"), page("ALL_PRIVILEGES")]
    assert UnityCatalogConnectionAccess(Client(pages=pages)).check("crm").allowed


def test_the_owner_is_allowed_without_reading_grants() -> None:
    client = Client(owner=ME, pages=[])
    assert UnityCatalogConnectionAccess(client).check("crm").allowed
    assert [kind for kind, _ in client.calls] == ["connection"]


def test_a_missing_privilege_names_the_identity_and_what_it_holds() -> None:
    result = UnityCatalogConnectionAccess(Client(pages=[page("CREATE_FOREIGN_CATALOG")])).check("crm")
    assert result == Access(allowed=False, identity=ME, cause="needs USE_CONNECTION; holds CREATE_FOREIGN_CATALOG")


@pytest.mark.parametrize("error", [PermissionDenied("denied token=abc123secret"), NotFound("no connection crm")])
def test_a_refused_read_is_a_denial_with_a_redacted_cause(error: Exception) -> None:
    result = UnityCatalogConnectionAccess(Client(error=error)).check("crm")
    assert not result.allowed
    assert result.identity == ME
    assert result.cause.startswith(type(error).__name__ + ": ")
    assert "abc123secret" not in result.cause


def test_an_unexpected_connection_error_is_raised() -> None:
    with pytest.raises(RuntimeError):
        UnityCatalogConnectionAccess(Client(error=RuntimeError("boom"))).check("crm")
