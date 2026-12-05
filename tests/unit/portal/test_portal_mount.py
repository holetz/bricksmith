"""What a panel may mount and read: a mounted application behind the session, read-only, the token and its own table."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from bricksmith.app.access import Access
from bricksmith.portal.config import PortalConfig, load
from bricksmith.portal.panel import Panel, PortalContext
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import EMAIL_HEADER, TOKEN_HEADER, create_portal
from bricksmith.portal.session import Session

if TYPE_CHECKING:
    from pathlib import Path

    import pytest
    from starlette.requests import Request

HOST = "127.0.0.1:9000"
TOKEN = "m" * 40
BEARER = {"authorization": f"Bearer {TOKEN}"}
JSON = {**BEARER, "content-type": "application/json"}


async def _echo(request: Request) -> JSONResponse:
    return JSONResponse({"method": request.method, "path": request.url.path})


class Mounter(Panel):
    id, title, section = "mounter", "Mounter", "engineering"

    def __init__(self, ident: str = "mounter") -> None:
        self.id = ident
        self.app = Starlette(routes=[Route("/thing", _echo, methods=["GET", "POST"])])
        self.seen: list[PortalContext] = []

    def mount(self, portal: Any) -> tuple[str, Any]:  # noqa: ANN401, ARG002
        return "/api/mounted", self.app

    def reads(self) -> dict[str, Any]:
        def who(ctx: PortalContext, _query: dict[str, str]) -> dict[str, Any]:
            self.seen.append(ctx)
            return {"token": ctx.token}

        return {"who": who}


class Point:
    def __init__(self, value: object) -> None:
        self.name, self.value = getattr(value, "id", "x"), value

    def load(self) -> object:
        return self.value


class Failing(Panel):
    id, title, section = "failing", "Failing", "engineering"

    def mount(self, portal: Any) -> tuple[str, Any]:  # noqa: ANN401, ARG002
        msg = "no app"
        raise RuntimeError(msg)


def _client(tmp_path: Path, panels: list[Panel], **options: Any) -> TestClient:  # noqa: ANN401
    registry = Registry.load(builtins=(), plugins=[Point(p) for p in panels])
    app = create_portal(
        registry, project=tmp_path, config=PortalConfig(), allowed_hosts=(HOST,), session=Session(TOKEN),
        access=Access(local_author="ana"), **options,
    )  # fmt: skip
    return TestClient(app, base_url=f"http://{HOST}")


def test_a_mounted_application_is_served_behind_the_session_once_per_path(tmp_path: Path) -> None:
    client = _client(tmp_path, [Mounter("a"), Mounter("b"), Failing()])
    assert client.get("/api/mounted/thing").status_code == 401
    reply = client.get("/api/mounted/thing", headers=BEARER)
    assert reply.json() == {"method": "GET", "path": "/api/mounted/thing"}
    assert client.post("/api/mounted/thing", headers=JSON, content="{}").status_code == 200
    assert client.get("/api/panels", headers=BEARER).status_code == 200  # the failing mount broke nothing


def test_read_only_refuses_every_change_of_a_mounted_application(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    client = _client(tmp_path, [Mounter()], read_only=True)
    with caplog.at_level(logging.INFO, logger="bricksmith.app.audit"):
        refused = client.post("/api/mounted/thing", headers=JSON, content="{}")
    assert refused.status_code == 403
    assert refused.json() == {"error": "the portal is read-only"}
    assert client.get("/api/mounted/thing", headers=BEARER).status_code == 200
    assert "route=POST /api/mounted/thing outcome=403" in caplog.text


def test_the_context_carries_the_callers_token_on_behalf_of_the_user_only(tmp_path: Path) -> None:
    panel = Mounter()
    local = _client(tmp_path, [panel])
    assert local.get("/api/panels/mounter/who", headers=BEARER).json() == {"token": None}
    registry = Registry.load(builtins=(), plugins=[Point(panel)])
    app = create_portal(
        registry, project=tmp_path, config=PortalConfig(), allowed_hosts=("app.example",), on_behalf_of=True
    )
    remote = TestClient(app, base_url="http://app.example")
    headers = {TOKEN_HEADER: "user-token", EMAIL_HEADER: "bo@example.com"}
    assert remote.get("/api/panels/mounter/who", headers=headers).json() == {"token": "user-token"}
    assert "user-token" not in repr(panel.seen[-1])


def test_the_monitoring_app_page_modules_are_served_for_the_screens(tmp_path: Path) -> None:
    client = _client(tmp_path, [Mounter()])
    assert client.get("/static/app/js/overview.js", headers=BEARER).status_code == 200
    assert client.get("/static/app/app.css", headers=BEARER).status_code == 200


def test_a_panel_owned_table_is_kept_and_other_unknown_keys_still_refused(tmp_path: Path) -> None:
    (tmp_path / "bricksmith.toml").write_text(
        '[portal]\nprofile = "free"\n[portal.monitoring]\nscope = "main.mon"\n', encoding="utf-8"
    )
    assert load(tmp_path).tables == {"monitoring": {"scope": "main.mon"}}
    (tmp_path / "bricksmith.toml").write_text("[portal]\nbogus = 1\n", encoding="utf-8")
    try:
        load(tmp_path)
    except Exception as error:  # noqa: BLE001
        assert "unknown keys: bogus" in str(error)  # noqa: PT017
    else:
        raise AssertionError
