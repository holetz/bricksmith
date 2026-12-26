"""The portal routes over fake panels, in local mode (session) and Databricks App mode (forwarded identity)."""
# ruff: noqa: ARG002, EM101 - the fakes keep the panel signatures and fail with a fixed message

from __future__ import annotations

import logging
import pwd
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest
from starlette.testclient import TestClient

from bricksmith.app.access import Access, Groups
from bricksmith.app.cache import ReadCache
from bricksmith.portal import server
from bricksmith.portal.config import PortalConfig, load
from bricksmith.portal.panel import SECTIONS, Action, InboxItem, Panel, PortalContext, Summary
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import EMAIL_HEADER, LOGO_POLICY, TOKEN_HEADER, create_portal
from bricksmith.portal.session import Session

if TYPE_CHECKING:
    from collections.abc import Callable, Collection
    from concurrent.futures import Future

HOST = "127.0.0.1:9000"
TOKEN = "k" * 40
BEARER = {"authorization": f"Bearer {TOKEN}"}


#: The built-ins these tests are about; other panels registered by sibling specs must not change their lists.
ONLY_ABOUT = ("bricksmith.portal.panels.about",)


class Point:
    def __init__(self, value: object) -> None:
        self.name, self.value = "point", value

    def load(self) -> object:
        return self.value


class Queue(Panel):
    id, title, section, source, cli = "queue", "Queue", "work", "fake store", "bricksmith queue --project {project}"
    screen = Path(__file__)

    def __init__(self) -> None:
        self.calls = 0

    def summary(self, ctx: PortalContext) -> Summary:
        return Summary("attention", 1, f"one waits for {ctx.identity}", self.source)

    def inbox(self, ctx: PortalContext) -> list[InboxItem]:
        return [InboxItem("queue", "a", "Approve", href="#/queue/a")]

    def reads(self) -> dict:
        def rows(_ctx: PortalContext, query: dict[str, str]) -> dict[str, Any]:
            self.calls += 1
            return {"rows": [query.get("q", "")]}

        def broken(_ctx: PortalContext, _query: dict[str, str]) -> None:
            raise RuntimeError("boom")

        return {"rows": rows, "broken": broken}


class Missing(Panel):
    id, title, section = "warehouse", "Warehouse", "data"

    def available(self, ctx: PortalContext) -> str | None:
        return "no warehouse configured"

    def reads(self) -> dict:
        return {"rows": lambda _ctx, _query: []}


@pytest.fixture
def portal_server_queue() -> Queue:
    return Queue()


def _local(tmp_path: Path, portal_server_queue: Queue, **options: Any) -> TestClient:  # noqa: ANN401
    registry = Registry.load(builtins=ONLY_ABOUT, plugins=[Point(portal_server_queue), Point(Missing())])
    app = create_portal(
        registry, project=tmp_path, config=PortalConfig(refresh_seconds=30), allowed_hosts=(HOST,),
        session=Session(TOKEN), access=Access(local_author="ana@example.com"), **options,
    )  # fmt: skip
    cast("Any", app).state.portal.summaries.wait_for = settle(0)  # no panel here is gated: wait for them all
    return TestClient(app, base_url=f"http://{HOST}")


def test_health_answers_without_a_session_and_everything_else_needs_one(
    tmp_path: Path, portal_server_queue: Queue
) -> None:
    client = _local(tmp_path, portal_server_queue)
    assert client.get("/api/health").json() == {"ok": True, "mode": "local"}
    assert client.get("/api/summary").status_code == 401
    assert client.get("/api/health", headers={"host": "evil.example:9000"}).status_code == 403


def test_panels_list_declarations_with_summaries_sections_and_settings(
    tmp_path: Path, portal_server_queue: Queue
) -> None:
    body = _local(tmp_path, portal_server_queue).get("/api/panels", headers=BEARER).json()
    assert body["project"] == tmp_path.name
    assert body["sections"] == list(SECTIONS)
    assert body["refresh_seconds"] == 30
    assert body["read_only"] is False
    assert body["connection"] == {"profile": None, "profile_state": "unset", "warehouse": None}
    by_id = {p["id"]: p for p in body["panels"]}
    assert list(by_id) == ["queue", "warehouse", "about"]
    assert by_id["queue"]["cli"] == f"bricksmith queue --project {tmp_path}"
    assert by_id["queue"]["summary"]["text"] == "one waits for ana@example.com"
    assert by_id["warehouse"]["summary"] == {
        "state": "unknown", "waiting": 0, "text": "", "source": "", "reason": "no warehouse configured",
        "unread": False, "partial": False, "unset": True,
    }  # fmt: skip


def test_summary_and_inbox_are_the_trays_aggregate(tmp_path: Path, portal_server_queue: Queue) -> None:
    client = _local(tmp_path, portal_server_queue)
    summary = client.get("/api/summary", headers=BEARER).json()
    assert summary["state"] == "attention"
    assert summary["waiting"] == 1
    assert summary["project"] == tmp_path.name
    assert summary["at"]
    assert summary["notifications"] is True
    inbox = client.get("/api/inbox", headers=BEARER).json()
    assert inbox["items"][0]["href"] == "#/queue/a"
    assert inbox["unread"] == []


def test_the_inbox_names_the_panel_it_could_not_read_and_keeps_the_rest(
    tmp_path: Path, portal_server_queue: Queue
) -> None:
    class Down(Panel):
        id, title, section = "down", "Down", "data"

        def inbox(self, ctx: PortalContext) -> list[InboxItem]:
            msg = "timed out\n  at line 7 of the driver"
            raise TimeoutError(msg)

    registry = Registry.load(builtins=ONLY_ABOUT, plugins=[Point(portal_server_queue), Point(Down())])
    app = create_portal(
        registry, project=tmp_path, config=PortalConfig(), allowed_hosts=(HOST,), session=Session(TOKEN)
    )
    body = TestClient(app, base_url=f"http://{HOST}").get("/api/inbox", headers=BEARER).json()
    assert [i["panel"] for i in body["items"]] == ["queue"]
    reason = "the inbox failed: the workspace did not answer in time; try again"
    assert body["unread"] == [{"panel": "down", "title": "Down", "reason": reason}]


def test_summary_carries_the_effective_notifications_setting(tmp_path: Path, portal_server_queue: Queue) -> None:
    registry = Registry.load(builtins=ONLY_ABOUT, plugins=[Point(portal_server_queue)])
    app = create_portal(
        registry, project=tmp_path, config=PortalConfig(notifications=False), allowed_hosts=(HOST,),
        session=Session(TOKEN), access=Access(local_author="ana@example.com"),
    )  # fmt: skip
    cast("Any", app).state.portal.summaries.wait_for = settle(0)
    summary = TestClient(app, base_url=f"http://{HOST}").get("/api/summary", headers=BEARER).json()
    assert summary["notifications"] is False


def test_reads_answer_refuse_unknown_and_turn_failures_into_unknown(tmp_path: Path, portal_server_queue: Queue) -> None:
    client = _local(tmp_path, portal_server_queue)
    assert client.get("/api/panels/queue/rows?q=x", headers=BEARER).json() == {"rows": ["x"]}
    assert client.get("/api/panels/queue/other", headers=BEARER).status_code == 404
    assert client.get("/api/panels/nothing/rows", headers=BEARER).status_code == 404
    unavailable = client.get("/api/panels/warehouse/rows", headers=BEARER)
    assert unavailable.status_code == 503
    assert unavailable.json() == {"error": "no warehouse configured", "state": "unknown"}
    failed = client.get("/api/panels/queue/broken", headers=BEARER)
    assert failed.status_code == 503
    assert failed.json() == {"error": "the read failed: RuntimeError", "state": "unknown"}


def test_reads_are_cached_per_identity_when_a_cache_is_on(tmp_path: Path, portal_server_queue: Queue) -> None:
    client = _local(tmp_path, portal_server_queue, cache=ReadCache())
    first = client.get("/api/panels/queue/rows?q=x", headers=BEARER)
    second = client.get("/api/panels/queue/rows?q=x", headers=BEARER)
    assert (first.headers["x-cache"], second.headers["x-cache"]) == ("miss", "hit")
    assert portal_server_queue.calls == 1


def test_writes_are_refused_read_only_or_absent_and_audited(
    tmp_path: Path, portal_server_queue: Queue, caplog: pytest.LogCaptureFixture
) -> None:
    headers = {**BEARER, "content-type": "application/json"}
    with caplog.at_level(logging.INFO, logger="bricksmith.app.audit"):
        assert (
            _local(tmp_path, portal_server_queue)
            .post("/api/panels/queue/rows", headers=headers, content="{}")
            .status_code
            == 404
        )
        refused = _local(tmp_path, portal_server_queue, read_only=True).post(
            "/api/panels/queue/x", headers=headers, content="{}"
        )
    assert refused.status_code == 403
    assert refused.json()["error"] == "the portal is read-only"
    assert "route=POST /api/panels/queue/x outcome=403" in caplog.text


def test_screens_and_static_files_are_served(tmp_path: Path, portal_server_queue: Queue) -> None:
    client = _local(tmp_path, portal_server_queue)
    screen = client.get("/screens/queue.js", headers=BEARER)
    assert screen.status_code == 200
    assert screen.headers["content-type"].startswith("text/javascript")
    assert client.get("/screens/warehouse.js", headers=BEARER).status_code == 404
    assert client.get("/static/vendor/manifest.json", headers=BEARER).status_code == 200
    assert client.get("/static/vendor/manifest.json").status_code == 401


def test_app_mode_takes_the_forwarded_identity_and_roles(tmp_path: Path, portal_server_queue: Queue) -> None:
    registry = Registry.load(builtins=(), plugins=[Point(portal_server_queue)])
    access = Access({"viewer": ("readers",)}, groups_for=lambda token: ["readers"] if token == "good" else [])  # noqa: S105
    app = create_portal(
        registry, project=tmp_path, config=PortalConfig(), allowed_hosts=(HOST,), on_behalf_of=True, access=access
    )
    cast("Any", app).state.portal.summaries.wait_for = settle(0)
    client = TestClient(app, base_url=f"http://{HOST}")
    assert client.get("/api/health").json()["mode"] == "app"
    assert client.get("/api/summary").status_code == 401
    viewer = {TOKEN_HEADER: "good", EMAIL_HEADER: "bo@example.com"}
    assert client.get("/api/summary", headers=viewer).json()["panels"][0]["text"] == "one waits for bo@example.com"
    assert client.get("/api/summary", headers={**viewer, TOKEN_HEADER: "bad"}).status_code == 403
    write = client.post("/api/panels/queue/x", headers={**viewer, "content-type": "application/json"}, content="{}")
    assert write.status_code == 403
    assert "needs operator" in write.json()["error"]


def test_a_local_portal_needs_a_session(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="needs a session"):
        create_portal(Registry([]), project=tmp_path, config=PortalConfig(), allowed_hosts=(HOST,))


def test_the_shell_page_kit_and_about_screen_are_served(tmp_path: Path, portal_server_queue: Queue) -> None:
    client = _local(tmp_path, portal_server_queue)
    page = client.get("/", headers=BEARER)
    assert page.status_code == 200
    assert '<script type="module" src="/static/js/shell.js"></script>' in page.text
    for path in ("/static/js/shell.js", "/static/js/kit.js", "/static/portal.css", "/screens/about.js"):
        assert client.get(path, headers=BEARER).status_code == 200, path
    assert "export function ScreenFooter" in client.get("/static/js/kit.js", headers=BEARER).text
    assert "export default function About" in client.get("/screens/about.js", headers=BEARER).text


def test_the_assistant_routes_ride_the_same_guards_and_the_portal_lists_no_provider_without_config(
    tmp_path: Path,
) -> None:
    app = create_portal(
        Registry.load(plugins=[Point(Queue())], builtins=()), project=tmp_path, config=PortalConfig(),
        allowed_hosts=(HOST,), session=Session(TOKEN), read_only=True,
    )  # fmt: skip
    client = TestClient(app, base_url=f"http://{HOST}", headers=BEARER)
    info = client.get("/api/assistant")
    assert info.status_code == 200
    assert info.json()["providers"] == []
    assert client.get("/api/assistant", headers={"host": "evil.example"}).status_code == 403
    assert TestClient(app, base_url=f"http://{HOST}").get("/api/assistant").status_code == 401
    refused = client.post("/api/assistant/chat", json={"message": "hi"})
    assert refused.status_code == 409


class Slow(Panel):
    """A panel whose summary waits for ``gate`` and counts its calls; one write that changes what it summarizes."""

    id, title, section, source = "slow", "Slow", "data", "fake warehouse"

    def __init__(self) -> None:
        self.gate, self.calls = threading.Event(), 0

    def summary(self, ctx: PortalContext) -> Summary:
        self.gate.wait(10)
        self.calls += 1
        return Summary("ok", text=f"computed {self.calls}", source=self.source)

    def writes(self) -> dict[str, Action]:
        return {"touch": Action(lambda _ctx, _body: {"done": True})}


def settle(pending: int) -> Callable[[Collection[Future[Summary]], float], None]:
    """Return a summary waiter that ignores the deadline and returns once only ``pending`` futures are still open."""

    def wait_for(futures: Collection[Future[Summary]], _seconds: float) -> None:
        limit = time.monotonic() + 30  # only a defect reaches it
        while sum(not future.done() for future in futures) > pending and time.monotonic() < limit:
            time.sleep(0.002)

    return wait_for


def _with_slow(tmp_path: Path, portal_server_queue: Queue, slow: Slow) -> TestClient:
    registry = Registry.load(builtins=(), plugins=[Point(portal_server_queue), Point(slow)])
    app = create_portal(
        registry, project=tmp_path, config=PortalConfig(), allowed_hosts=(HOST,), session=Session(TOKEN),
        access=Access(local_author="ana@example.com"),
    )  # fmt: skip
    summaries = cast("Any", app).state.portal.summaries
    summaries.wait_for = settle(0 if slow.gate.is_set() else 1)  # only a gated panel stays open
    # A fixed clock: on the real one a cache bucket may end between two requests and add a background refresh.
    summaries._clock = summaries.cache._clock = lambda: 0.0  # noqa: SLF001
    return TestClient(app, base_url=f"http://{HOST}")


def test_a_slow_panel_never_blocks_the_panel_list_or_the_summary(tmp_path: Path, portal_server_queue: Queue) -> None:
    slow = Slow()
    client = _with_slow(tmp_path, portal_server_queue, slow)
    panels = {p["id"]: p for p in client.get("/api/panels", headers=BEARER).json()["panels"]}
    summary = client.get("/api/summary", headers=BEARER).json()
    assert panels["slow"]["summary"]["pending"] is True
    assert panels["slow"]["summary"]["state"] == "unknown"
    assert panels["slow"]["summary"]["reason"] == ""
    assert panels["queue"]["summary"]["text"] == "one waits for ana@example.com"
    assert summary["state"] == "attention"
    assert {row["id"]: row.get("pending", False) for row in summary["panels"]} == {"queue": False, "slow": True}
    slow.gate.set()
    cast("Any", client.app).state.portal.summaries.wait_for = settle(0)  # the computation the first request started
    panels = {p["id"]: p for p in client.get("/api/panels", headers=BEARER).json()["panels"]}
    assert panels["slow"]["summary"]["text"] == "computed 1"
    assert slow.calls == 1


def test_a_write_drops_the_panels_cached_summary(tmp_path: Path, portal_server_queue: Queue) -> None:
    slow = Slow()
    slow.gate.set()
    client = _with_slow(tmp_path, portal_server_queue, slow)
    assert client.get("/api/summary", headers=BEARER).json()["panels"][1]["text"] == "computed 1"
    headers = {**BEARER, "content-type": "application/json"}
    assert client.post("/api/panels/slow/touch", headers=headers, content="{}").status_code == 200
    assert client.get("/api/summary", headers=BEARER).json()["panels"][1]["text"] == "computed 2"


def test_warm_computes_the_local_summaries_before_any_request(tmp_path: Path, portal_server_queue: Queue) -> None:
    slow = Slow()
    client = _with_slow(tmp_path, portal_server_queue, slow)
    portal = cast("Any", client.app).state.portal
    portal.warm()
    slow.gate.set()
    portal.summaries.wait_for = settle(0)
    assert client.get("/api/summary", headers=BEARER).json()["panels"][1]["text"] == "computed 1"
    assert slow.calls == 1


def test_without_a_brand_the_project_name_and_the_default_accent_are_served(
    tmp_path: Path, portal_server_queue: Queue
) -> None:
    client = _local(tmp_path, portal_server_queue)
    assert client.get("/api/panels", headers=BEARER).json()["brand"] == {
        "name": tmp_path.name, "accent": None, "logo": None,
    }  # fmt: skip
    sheet = client.get("/brand.css", headers=BEARER)
    assert sheet.headers["content-type"].startswith("text/css")
    assert "{" not in sheet.text
    assert client.get("/brand/logo", headers=BEARER).status_code == 404


@pytest.mark.parametrize(("name", "media"), [("logo.svg", "image/svg+xml"), ("logo.png", "image/png")])
def test_the_declared_logo_and_accent_are_served(
    tmp_path: Path, portal_server_queue: Queue, name: str, media: str
) -> None:
    data = b"\x89PNG\r\n\x1a\nbytes" if name.endswith("png") else b"<svg xmlns='http://www.w3.org/2000/svg'/>"
    (tmp_path / name).write_bytes(data)
    (tmp_path / "bricksmith.toml").write_text(
        f'[portal.brand]\nlogo = "{name}"\nname = "Acme"\naccent = "#0a7d55"\n', encoding="utf-8"
    )
    registry = Registry.load(builtins=ONLY_ABOUT, plugins=[Point(portal_server_queue)])
    app = create_portal(
        registry, project=tmp_path, config=load(tmp_path), allowed_hosts=(HOST,), session=Session(TOKEN)
    )  # fmt: skip
    client = TestClient(app, base_url=f"http://{HOST}")
    assert client.get("/brand/logo").status_code == 401
    (tmp_path / name).write_bytes(b"changed after the start")
    logo = client.get("/brand/logo", headers=BEARER)
    assert (logo.status_code, logo.content, logo.headers["content-type"]) == (200, data, media)
    assert logo.headers["x-content-type-options"] == "nosniff"
    assert logo.headers.get_list("content-security-policy") == [LOGO_POLICY]
    assert "--primary: #0a7d55;" in client.get("/brand.css", headers=BEARER).text
    assert client.get("/api/panels", headers=BEARER).json()["brand"] == {
        "name": "Acme", "accent": "#0a7d55", "logo": "/brand/logo",
    }  # fmt: skip
    for path in ("/brand/bricksmith.toml", "/brand/logo/../bricksmith.toml", f"/brand/logo/{name}"):
        assert client.get(path, headers=BEARER).status_code == 404


@pytest.mark.parametrize(
    ("full", "shown"), [("Ana Moss,Room 4,,", "Ana Moss"), ("", ""), ("amoss", ""), ("ana@example.com", "")]
)
def test_the_local_person_is_named_as_the_system_names_the_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, full: str, shown: str
) -> None:
    monkeypatch.setattr(server, "_local_user", lambda: "amoss")
    monkeypatch.setattr(pwd, "getpwnam", lambda _login: SimpleNamespace(pw_gecos=full))
    app = create_portal(
        Registry([]), project=tmp_path, config=PortalConfig(), allowed_hosts=(HOST,), session=Session(TOKEN)
    )
    body = TestClient(app, base_url=f"http://{HOST}").get("/api/panels", headers=BEARER).json()
    assert body["person"] == shown


def test_a_user_the_system_does_not_know_and_a_declared_author_have_no_name(
    tmp_path: Path, portal_server_queue: Queue, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server, "_local_user", lambda: "no-such-login-here")
    assert server._local_name("no-such-login-here") == ""  # noqa: SLF001 - a container's user
    client = _local(tmp_path, portal_server_queue)  # an e-mail signs the writes
    assert client.get("/api/panels", headers=BEARER).json()["person"] == ""


def test_an_app_names_the_person_by_the_display_name_and_never_by_a_header(
    tmp_path: Path, portal_server_queue: Queue
) -> None:
    named = {"good": Groups(["readers"], display_name="Ana Moss"), "bare": Groups(["readers"], display_name="ana@x")}
    app = create_portal(
        Registry([portal_server_queue]), project=tmp_path, config=PortalConfig(), allowed_hosts=(HOST,),
        on_behalf_of=True, access=Access({"viewer": ("readers",)}, groups_for=lambda token: named[token or ""]),
    )  # fmt: skip
    client = TestClient(app, base_url=f"http://{HOST}")
    for token, shown in (("good", "Ana Moss"), ("bare", "")):
        headers = {TOKEN_HEADER: token, EMAIL_HEADER: "ana@x", "x-forwarded-preferred-username": "ana.moss"}
        assert client.get("/api/panels", headers=headers).json()["person"] == shown
