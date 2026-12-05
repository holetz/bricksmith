"""The portal's panel writes: declared actions, roles, read-only, JSON bodies, refusals and cache invalidation."""
# ruff: noqa: ARG002 - the fakes keep the panel signatures

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import pytest
from starlette.testclient import TestClient

from bricksmith.app.access import Access
from bricksmith.app.cache import ReadCache
from bricksmith.app.guards import Refused
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panel import Action, Panel, PortalContext
from bricksmith.portal.registry import Registry, Unavailable
from bricksmith.portal.server import EMAIL_HEADER, TOKEN_HEADER, create_portal
from bricksmith.portal.session import Session

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

HOST = "127.0.0.1:9000"
TOKEN = "w" * 40
JSON = {"authorization": f"Bearer {TOKEN}", "content-type": "application/json"}


class Point:
    def __init__(self, value: object) -> None:
        self.name, self.value = "point", value

    def load(self) -> object:
        return self.value


class Notes(Panel):
    id, title, section = "notes", "Notes", "work"

    def __init__(self) -> None:
        self.notes: list[str] = []
        self.reads_done = 0
        self.seen: list[PortalContext] = []
        self.down = ""

    def available(self, ctx: PortalContext) -> str | None:
        return self.down or None

    def reads(self) -> dict:
        def rows(ctx: PortalContext, _query: Mapping[str, str]) -> dict[str, Any]:
            self.reads_done += 1
            self.seen.append(ctx)
            return {"rows": list(self.notes)}

        return {"rows": rows}

    def writes(self) -> dict[str, Action]:
        def add(_ctx: PortalContext, body: Mapping[str, Any]) -> dict[str, Any]:
            text = str(body.get("text", ""))
            if not text:
                raise Refused(422, "a note needs text")
            if text == "stale":
                raise Refused(409, "the notes changed since you read them")
            self.notes.append(text)
            return {"ok": True, "count": len(self.notes)}

        def clear(_ctx: PortalContext, _body: Mapping[str, Any]) -> dict[str, Any]:
            self.notes.clear()
            return {"ok": True}

        return {"add": Action(add), "clear": Action(clear, role="approver")}


@pytest.fixture
def notes() -> Notes:
    return Notes()


def _local(tmp_path: Path, notes: Notes, **options: Any) -> TestClient:  # noqa: ANN401
    registry = Registry.load(builtins=(), plugins=[Point(notes)])
    app = create_portal(
        registry, project=tmp_path, config=PortalConfig(), allowed_hosts=(HOST,), session=Session(TOKEN),
        access=Access(local_author="ana@example.com"), **options,
    )  # fmt: skip
    return TestClient(app, base_url=f"http://{HOST}")


def test_an_action_refuses_a_role_a_write_cannot_ask_for() -> None:
    with pytest.raises(ValueError, match="operator or approver"):
        Action(lambda _ctx, _body: None, role="viewer")


def test_the_declaration_lists_the_writes(tmp_path: Path, notes: Notes) -> None:
    panels = _local(tmp_path, notes).get("/api/panels", headers=JSON).json()["panels"]
    assert panels[0]["writes"] == ["add", "clear"]


def test_a_write_runs_on_the_json_body_and_is_audited(
    tmp_path: Path, notes: Notes, caplog: pytest.LogCaptureFixture
) -> None:
    client = _local(tmp_path, notes)
    with caplog.at_level(logging.INFO, logger="bricksmith.app.audit"):
        done = client.post("/api/panels/notes/add", headers=JSON, json={"text": "first"})
    assert done.status_code == 200
    assert done.json() == {"ok": True, "count": 1}
    assert notes.notes == ["first"]
    assert "route=POST /api/panels/notes/add outcome=200" in caplog.text


def test_a_panel_refusal_keeps_its_status_and_message(tmp_path: Path, notes: Notes) -> None:
    client = _local(tmp_path, notes)
    empty = client.post("/api/panels/notes/add", headers=JSON, json={})
    assert (empty.status_code, empty.json()) == (422, {"error": "a note needs text"})
    stale = client.post("/api/panels/notes/add", headers=JSON, json={"text": "stale"})
    assert stale.status_code == 409
    assert notes.notes == []


def test_a_body_that_is_not_a_json_object_is_refused(tmp_path: Path, notes: Notes) -> None:
    client = _local(tmp_path, notes)
    assert client.post("/api/panels/notes/add", headers=JSON, content="[1]").status_code == 400
    assert client.post("/api/panels/notes/add", headers=JSON, content="{nope").status_code == 400
    assert notes.notes == []


def test_unknown_writes_and_panels_are_not_found(tmp_path: Path, notes: Notes) -> None:
    client = _local(tmp_path, notes)
    assert client.post("/api/panels/notes/rows", headers=JSON, json={}).status_code == 404
    assert client.post("/api/panels/other/add", headers=JSON, json={}).status_code == 404


def test_read_only_refuses_every_write_before_running_it(tmp_path: Path, notes: Notes) -> None:
    client = _local(tmp_path, notes, read_only=True)
    refused = client.post("/api/panels/notes/add", headers=JSON, json={"text": "x"})
    assert (refused.status_code, refused.json()["error"]) == (403, "the portal is read-only")
    assert notes.notes == []
    client.get("/api/panels/notes/rows", headers=JSON)
    assert notes.seen[-1].extras["read_only"] is True


def test_an_unavailable_panel_answers_503_unknown(tmp_path: Path, notes: Notes) -> None:
    notes.down = "no store branch"
    answer = _local(tmp_path, notes).post("/api/panels/notes/add", headers=JSON, json={"text": "x"})
    assert answer.status_code == 503
    assert answer.json() == {"error": "no store branch", "state": "unknown"}


def test_the_registry_write_mirrors_the_read(tmp_path: Path, notes: Notes) -> None:
    registry = Registry([notes])
    ctx = PortalContext(tmp_path, PortalConfig())
    assert registry.write(notes, "add", ctx, {"text": "x"}) == {"ok": True, "count": 1}
    with pytest.raises(KeyError):
        registry.write(notes, "nothing", ctx, {})
    notes.down = "gone"
    with pytest.raises(Unavailable, match="gone"):
        registry.write(notes, "add", ctx, {"text": "y"})


def test_a_write_drops_the_panels_cached_reads(tmp_path: Path, notes: Notes) -> None:
    client = _local(tmp_path, notes, cache=ReadCache())
    assert client.get("/api/panels/notes/rows", headers=JSON).headers["x-cache"] == "miss"
    assert client.get("/api/panels/notes/rows", headers=JSON).headers["x-cache"] == "hit"
    client.post("/api/panels/notes/add", headers=JSON, json={"text": "fresh"})
    after = client.get("/api/panels/notes/rows", headers=JSON)
    assert after.headers["x-cache"] == "miss"
    assert after.json() == {"rows": ["fresh"]}


def test_an_approver_write_needs_the_approver_role(tmp_path: Path, notes: Notes) -> None:
    roles = {"good-op": ["ops"], "good-ap": ["ops", "leads"]}
    access = Access({"operator": ("ops",), "approver": ("leads",)}, groups_for=lambda token: roles.get(token or "", []))
    registry = Registry.load(builtins=(), plugins=[Point(notes)])
    app = create_portal(registry, project=tmp_path, config=PortalConfig(), allowed_hosts=(HOST,), on_behalf_of=True,
                        access=access)  # fmt: skip
    client = TestClient(app, base_url=f"http://{HOST}")
    operator = {TOKEN_HEADER: "good-op", EMAIL_HEADER: "op@example.com", "content-type": "application/json"}
    approver = {**operator, TOKEN_HEADER: "good-ap", EMAIL_HEADER: "lead@example.com"}
    assert client.post("/api/panels/notes/add", headers=operator, json={"text": "x"}).status_code == 200
    refused = client.post("/api/panels/notes/clear", headers=operator, json={})
    assert refused.status_code == 403
    assert "needs approver" in refused.json()["error"]
    assert notes.notes == ["x"]
    assert client.post("/api/panels/notes/clear", headers=approver, json={}).status_code == 200
    assert notes.notes == []
