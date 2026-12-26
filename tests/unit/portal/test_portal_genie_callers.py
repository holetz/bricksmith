"""Genie in a Databricks App: each caller's reads go out with their own token, and no client outlives its request."""

from __future__ import annotations

import gc
import json
import threading
import weakref
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

import pytest
from starlette.testclient import TestClient

from bricksmith.app.cache import ReadCache
from bricksmith.errors import ConfigError
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.genie.api import SdkGenie
from bricksmith.portal.genie.models import Space
from bricksmith.portal.panel import PortalContext
from bricksmith.portal.panels.genie import Genie
from bricksmith.portal.registry import Registry, Unavailable
from bricksmith.portal.server import EMAIL_HEADER, TOKEN_HEADER, create_portal
from tests.unit.portal.test_portal_genie import FakeApi

if TYPE_CHECKING:
    from pathlib import Path

HOST = "127.0.0.1:9000"
NEEDS = "Genie needs an explicit Databricks profile"


class Owned(FakeApi):
    """A Genie API whose one space is named after the access it was built with."""

    def __init__(self, owner: str) -> None:
        self.owner = owner

    def spaces(self) -> list[Space]:
        return [Space("s1", f"space of {self.owner}", "", ("c.s.orders",))]


class Built:
    """Stands for ``SdkGenie.connect``: what each client was built with, and whether the client is still alive."""

    def __init__(self) -> None:
        self.owners: list[str] = []
        self.clients: list[weakref.ref[Owned]] = []
        self.together: threading.Barrier | None = None

    def __call__(self, profile: str | None, token: str | None = None, host: str | None = None) -> Owned:  # noqa: ARG002
        if profile is None and token is None:
            raise ConfigError(NEEDS)
        owner = profile or str(token)  # as the real one: a profile, when given, wins
        self.owners.append(owner)
        if self.together is not None:
            self.together.wait(timeout=30)
        client = Owned(owner)
        self.clients.append(weakref.ref(client))
        return client


@pytest.fixture
def built(monkeypatch: pytest.MonkeyPatch) -> Built:
    found = Built()
    monkeypatch.setattr(SdkGenie, "connect", found)
    return found


def _ctx(tmp_path: Path, token: str | None, profile: str | None = None) -> PortalContext:
    tables = {"genie": {"triage_path": str(tmp_path / "t.jsonl")}}
    who = f"{token}@example.com" if token else ""
    return PortalContext(tmp_path, PortalConfig(profile=profile, tables=tables), identity=who, token=token)


def _title(panel: Genie, ctx: PortalContext) -> str:
    return panel.spaces(ctx, {})["spaces"][0]["title"]


def _app(tmp_path: Path, panel: Genie, profile: str | None = None) -> TestClient:
    config = _ctx(tmp_path, None, profile).config
    app = create_portal(
        Registry([panel]), project=tmp_path, config=config, allowed_hosts=(HOST,), on_behalf_of=True, cache=ReadCache()
    )
    return TestClient(app, base_url=f"http://{HOST}")


def _spaces(client: TestClient, who: str) -> Any:  # noqa: ANN401 - the reply
    headers = {TOKEN_HEADER: f"token-{who}", EMAIL_HEADER: f"{who}@example.com"}
    return client.get("/api/panels/genie/spaces", headers=headers)


def test_each_caller_reads_with_their_own_token_and_the_client_is_dropped(tmp_path: Path, built: Built) -> None:
    panel = Genie()
    assert _title(panel, _ctx(tmp_path, "a")) == "space of a"
    assert _title(panel, _ctx(tmp_path, "b")) == "space of b"
    gc.collect()
    assert [client() for client in built.clients] == [None, None]


def test_two_callers_at_once_get_their_own_answers(tmp_path: Path, built: Built) -> None:
    built.together = threading.Barrier(2)  # neither client is ready before both requests are inside the panel
    client = _app(tmp_path, Genie())
    with ThreadPoolExecutor(2) as pool:
        ana, bo = pool.map(lambda who: _spaces(client, who).json(), ("ana", "bo"))
    assert ana["spaces"][0]["title"] == "space of token-ana"
    assert bo["spaces"][0]["title"] == "space of token-bo"


def test_the_kept_answers_are_apart_by_person(tmp_path: Path, built: Built) -> None:
    client = _app(tmp_path, Genie())
    replies = [_spaces(client, who) for who in ("ana", "bo", "ana", "bo")]
    assert [r.headers["x-cache"] for r in replies] == ["miss", "miss", "hit", "hit"]
    titles = [r.json()["spaces"][0]["title"] for r in replies]
    assert titles == ["space of token-ana", "space of token-bo"] * 2
    assert built.owners == ["token-ana", "token-bo"]


@pytest.mark.parametrize("token", [None, ""])
def test_a_caller_with_no_access_is_refused_whoever_came_before(
    tmp_path: Path, built: Built, token: str | None
) -> None:
    panel = Genie()
    _title(panel, _ctx(tmp_path, "a"))
    ctx = _ctx(tmp_path, token)
    assert NEEDS in (panel.available(ctx) or "")
    with pytest.raises(Unavailable, match=NEEDS):
        Registry([panel]).read(panel, "spaces", ctx, {})
    with pytest.raises(ConfigError, match=NEEDS):
        panel.api(ctx)
    assert built.owners == ["a"]


def test_the_app_turns_away_a_request_without_a_token_after_one_with_it(tmp_path: Path, built: Built) -> None:
    client = _app(tmp_path, Genie())
    assert _spaces(client, "ana").status_code == 200
    reply = client.get("/api/panels/genie/spaces", headers={EMAIL_HEADER: "ana@example.com"})
    assert (reply.status_code, "space of" in reply.text) == (401, False)
    assert built.owners == ["token-ana"]


def test_the_client_of_the_profile_is_built_once_also_by_two_callers_at_once(tmp_path: Path, built: Built) -> None:
    panel, start = Genie(), threading.Barrier(4)

    def read(_n: int) -> str:
        start.wait(timeout=30)
        return _title(panel, _ctx(tmp_path, None, "free"))

    with ThreadPoolExecutor(4) as pool:
        assert set(pool.map(read, range(4))) == {"space of free"}
    assert built.owners == ["free"]


def test_a_token_goes_before_the_profile_as_in_the_other_panels(tmp_path: Path, built: Built) -> None:
    panel = Genie()
    for token, owner in ((None, "free"), ("a", "a"), ("b", "b"), (None, "free")):
        assert _title(panel, _ctx(tmp_path, token, "free")) == f"space of {owner}"
    assert built.owners == ["free", "a", "b"]


def test_the_real_client_sends_each_callers_token_at_once_beside_the_apps_own_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    requests = pytest.importorskip("requests")
    pytest.importorskip("databricks.sdk")

    def answer(_self: object, request: Any, **_options: Any) -> Any:  # noqa: ANN401 - what an HTTP adapter does
        """Answer as the workspace of whoever signed the request: one space, with the token that asked for its title."""
        sender = request.headers.get("Authorization", "")
        space = {"space_id": "s1", "title": sender}
        found = requests.Response()
        found.status_code, found.request, found.url = 200, request, request.url
        found.headers["Content-Type"] = "application/json"
        listed = request.path_url.partition("?")[0].endswith("/spaces")
        found._content = json.dumps({"spaces": [space]} if listed else space).encode()  # noqa: SLF001 - as an adapter
        return found

    monkeypatch.setattr("requests.adapters.HTTPAdapter.send", answer)
    monkeypatch.setenv("DATABRICKS_CONFIG_FILE", str(tmp_path / "none"))
    for name, value in (("HOST", "https://example.invalid"), ("CLIENT_ID", "app"), ("CLIENT_SECRET", "app-secret")):
        monkeypatch.setenv(f"DATABRICKS_{name}", value)
    client = _app(tmp_path, Genie())
    people = [f"p{n}" for n in range(12)]  # each a new person, so no answer comes from the cache
    with ThreadPoolExecutor(6) as pool:
        titles = [r.json()["spaces"][0]["title"] for r in pool.map(lambda who: _spaces(client, who), people)]
    assert titles == [f"Bearer token-{who}" for who in people]
