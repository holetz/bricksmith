"""Under a Databricks App every write to the specs is refused before the project's launcher starts."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import pytest
from starlette.testclient import TestClient

from bricksmith.app.access import Access
from bricksmith.mlops.store import ModelStore
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.models import StoreRegistry
from bricksmith.portal.panels.genie import Genie
from bricksmith.portal.panels.models import Models
from bricksmith.portal.panels.quality import Quality
from bricksmith.portal.panels.tasks import PANEL as TASKS
from bricksmith.portal.panels.tasks import Tasks
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import EMAIL_HEADER, TOKEN_HEADER, create_portal
from bricksmith.portal.session import Session
from bricksmith.portal.work.refusals import APP_WRITES
from tests.unit.portal.test_portal_genie import FakeApi
from tests.unit.portal.test_portal_models import CHURN, SCOPE, fake_client
from tests.unit.portal.test_portal_tasks import FakeWork

if TYPE_CHECKING:
    from pathlib import Path

HOST = "127.0.0.1:9000"
BEARER = "a" * 40
ROLES = ("viewer", "operator", "approver")
#: The writes as the panel declares them, and one body every one of them accepts: no write is listed by hand.
WRITES = sorted(TASKS.writes())
BODY = {"spec": "9", "before": "8", "version": "x", "title": "t", "problem": "p", "text": "n"}
#: A launcher that only records that it was started.
LAUNCHER = """import pathlib, sys
with pathlib.Path(__file__).with_name("started").open("a") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")
print('{"ok": true, "id": 1, "specs": [], "ready": {"ok": true}}')
"""


def _project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("QUENCHING_CQ", raising=False)
    launcher = tmp_path / ".agents" / "quenching" / "bin" / "cq"
    launcher.parent.mkdir(parents=True)
    launcher.write_text(LAUNCHER)
    (launcher.parent / "cq.cmd").write_text(f'@python "{launcher}" %*\n')
    return tmp_path


def _started(root: Path) -> bool:
    return (root / ".agents" / "quenching" / "bin" / "started").exists()


def _client(root: Path, role: str, *, app_mode: bool) -> tuple[TestClient, dict[str, str]]:
    """Return the portal over the Tasks panel on its default work source: the project's launcher."""
    registry, config = Registry([Tasks()]), PortalConfig()
    if app_mode:
        access = Access({role: ("group",)}, groups_for=lambda _token: ["group"])
        app = create_portal(
            registry, project=root, config=config, allowed_hosts=(HOST,), on_behalf_of=True, access=access
        )
        headers = {TOKEN_HEADER: "caller-token", EMAIL_HEADER: "bo@example.com"}
    else:
        app = create_portal(
            registry, project=root, config=config, allowed_hosts=(HOST,), session=Session(BEARER),
            access=Access(local_author="ana@example.com"),
        )  # fmt: skip
        headers = {"authorization": f"Bearer {BEARER}"}
    return TestClient(app, base_url=f"http://{HOST}"), {**headers, "content-type": "application/json"}


def _post(client: TestClient, headers: dict[str, str], route: str, body: dict[str, str]) -> Any:  # noqa: ANN401
    return client.post(f"/api/panels/{route}", headers=headers, json=body)


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("name", WRITES)
def test_the_tasks_panel_refuses_the_write_in_the_app_before_the_launcher_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, role: str
) -> None:
    root = _project(tmp_path, monkeypatch)
    client, headers = _client(root, role, app_mode=True)
    reply = _post(client, headers, f"tasks/{name}", BODY)
    assert reply.status_code == 403, reply.text
    assert not _started(root)


@pytest.mark.parametrize("token", [None, ""])
@pytest.mark.parametrize("name", WRITES)
def test_an_app_request_without_a_token_is_turned_away_before_the_launcher_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, token: str | None
) -> None:
    root = _project(tmp_path, monkeypatch)
    client, headers = _client(root, "approver", app_mode=True)
    headers = {k: v for k, v in headers.items() if k != TOKEN_HEADER}
    if token is not None:
        headers[TOKEN_HEADER] = token
    assert _post(client, headers, f"tasks/{name}", BODY).status_code == 401
    assert client.get("/api/panels/tasks/board", headers=headers).status_code == 401
    assert not _started(root)


@pytest.mark.parametrize("name", WRITES)
def test_a_local_portal_still_sends_the_write_to_the_launcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    root = _project(tmp_path, monkeypatch)
    client, headers = _client(root, "approver", app_mode=False)
    _post(client, headers, f"tasks/{name}", BODY)
    assert _started(root)


def _waiting_specs() -> Registry:
    """Return the Tasks panel over a source with a spec waiting for approval."""
    return Registry([Tasks(source=cast("Any", FakeWork()))])


def _app_tasks(tmp_path: Path) -> tuple[TestClient, dict[str, str]]:
    """Return an app-mode portal over the Tasks panel and a source with a spec waiting for approval."""
    access = Access({"approver": ("group",)}, groups_for=lambda _token: ["group"])
    app = create_portal(
        _waiting_specs(), project=tmp_path, config=PortalConfig(), allowed_hosts=(HOST,), on_behalf_of=True,
        access=access,
    )  # fmt: skip
    return TestClient(app, base_url=f"http://{HOST}"), {TOKEN_HEADER: "caller-token", EMAIL_HEADER: "bo@example.com"}


def test_the_refusal_says_why_in_fixed_words(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, headers = _client(_project(tmp_path, monkeypatch), "approver", app_mode=True)
    reply = _post(client, headers, "tasks/capture", {"title": "secret-in-body", "problem": "p"})
    assert reply.json() == {"error": APP_WRITES}
    assert "bricksmith portal serve" in APP_WRITES


def test_the_tasks_panel_offers_no_write_in_the_app_and_keeps_the_reads(tmp_path: Path) -> None:
    client, headers = _app_tasks(tmp_path)
    [panel] = client.get("/api/panels", headers=headers).json()["panels"]
    assert panel["writes"] == []
    assert [link["create"] for link in panel["links"]] == [False]
    board = client.get("/api/panels/tasks/board", headers=headers).json()
    assert (board["writable"], board["can_approve"], board["writes_off"]) == (False, False, APP_WRITES)
    assert board["total"] > 0
    spec = client.get("/api/panels/tasks/spec?id=12", headers=headers).json()
    assert (spec["writable"], spec["writes_off"]) == (False, APP_WRITES)
    items = client.get("/api/inbox", headers=headers).json()["items"]
    assert items
    assert [item["action"] for item in items if item["action"]] == []


def test_the_local_portal_keeps_its_offers(tmp_path: Path) -> None:
    app = create_portal(
        _waiting_specs(), project=tmp_path, config=PortalConfig(), allowed_hosts=(HOST,), session=Session(BEARER),
        access=Access(local_author="ana@example.com"),
    )  # fmt: skip
    client, headers = TestClient(app, base_url=f"http://{HOST}"), {"authorization": f"Bearer {BEARER}"}
    [panel] = client.get("/api/panels", headers=headers).json()["panels"]
    assert panel["writes"] == ["approve", "capture", "note", "rank"]
    board = client.get("/api/panels/tasks/board", headers=headers).json()
    assert board["writable"]
    assert "writes_off" not in board
    spec = client.get("/api/panels/tasks/spec?id=12", headers=headers).json()
    assert (spec["can_approve"], sorted(spec["version"])) == (True, ["sections", "title"])
    items = client.get("/api/inbox", headers=headers).json()["items"]  # Home shows no text: its item opens the spec
    assert [(i["href"], i["action"]) for i in items if i["kind"] == "approval"] == [("#/tasks/spec:12", {})]


def _triage(decision: str) -> dict[str, str]:
    return {"space": "s1", "conversation": "c1", "message": "m2", "class": "join", "decision": decision}


#: The captures outside the Tasks panel: the route and a body the panel accepts.
CAPTURES = [
    pytest.param("genie/triage", _triage("fix"), id="genie-fix"),
    pytest.param("models/review", {"name": CHURN, "reason": "drift"}, id="models-review"),
    pytest.param("quality/gap-spec", {"dimension": "completeness"}, id="quality-gap"),
]


def _others(root: Path, role: str, *, app_mode: bool) -> tuple[TestClient, dict[str, str]]:
    """Return the portal over Genie, Models and Quality, each on its default work source: the project's launcher."""
    registry = Registry(
        [
            Genie(api=FakeApi()),
            Models(StoreRegistry(ModelStore(fake_client())), lambda _ctx: {}),
            Quality(),
        ]
    )
    tables = {
        "genie": {"triage_path": str(root / "triage.jsonl")},
        "models": {"scopes": [SCOPE]},
        "quality": {"dimensions": ["completeness"], "evidence": []},
    }
    config = PortalConfig(profile="explicit", tables=tables)
    if app_mode:
        access = Access({role: ("group",)}, groups_for=lambda _token: ["group"])
        app = create_portal(
            registry, project=root, config=config, allowed_hosts=(HOST,), on_behalf_of=True, access=access
        )
        headers = {TOKEN_HEADER: "caller-token", EMAIL_HEADER: "bo@example.com"}
    else:
        app = create_portal(
            registry, project=root, config=config, allowed_hosts=(HOST,), session=Session(BEARER),
            access=Access(local_author="ana@example.com"),
        )  # fmt: skip
        headers = {"authorization": f"Bearer {BEARER}"}
    return TestClient(app, base_url=f"http://{HOST}"), {**headers, "content-type": "application/json"}


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize(("route", "body"), CAPTURES)
def test_the_app_refuses_a_capture_before_the_launcher_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str, body: dict[str, str], role: str
) -> None:
    root = _project(tmp_path, monkeypatch)
    client, headers = _others(root, role, app_mode=True)
    reply = _post(client, headers, route, body)
    assert reply.status_code == 403, reply.text
    if role != "viewer":  # the server turns a viewer away before any panel
        assert reply.json() == {"error": APP_WRITES}
    assert not _started(root)
    assert not (root / "triage.jsonl").exists()


@pytest.mark.parametrize(("route", "body"), CAPTURES)
def test_a_local_portal_still_sends_the_capture_to_the_launcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str, body: dict[str, str]
) -> None:
    root = _project(tmp_path, monkeypatch)
    client, headers = _others(root, "approver", app_mode=False)
    _post(client, headers, route, body)
    assert _started(root)


@pytest.mark.parametrize("decision", ["backlog", "discard"])
def test_the_app_keeps_the_genie_decisions_that_write_no_spec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decision: str
) -> None:
    root = _project(tmp_path, monkeypatch)
    client, headers = _others(root, "operator", app_mode=True)
    reply = _post(client, headers, "genie/triage", _triage(decision))
    assert reply.status_code == 200, reply.text
    assert decision in (root / "triage.jsonl").read_text(encoding="utf-8")
    assert not _started(root)


def test_the_app_offers_none_of_the_captures_and_says_why(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, headers = _others(_project(tmp_path, monkeypatch), "approver", app_mode=True)
    declared = {p["id"]: p["writes"] for p in client.get("/api/panels", headers=headers).json()["panels"]}
    assert declared == {"genie": ["suggest", "triage"], "models": [], "quality": []}
    classes = client.get("/api/panels/genie/classes", headers=headers).json()
    assert (classes["decisions"], classes["writes_off"]) == (["backlog", "discard"], APP_WRITES)
    assert client.get("/api/panels/models/list", headers=headers).json()["writes_off"] == APP_WRITES
    assert client.get("/api/panels/quality/grid", headers=headers).json()["writes_off"] == APP_WRITES


def test_the_local_portal_keeps_the_captures_on_offer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, headers = _others(_project(tmp_path, monkeypatch), "approver", app_mode=False)
    declared = {p["id"]: p["writes"] for p in client.get("/api/panels", headers=headers).json()["panels"]}
    assert declared == {"genie": ["suggest", "triage"], "models": ["review"], "quality": ["gap-spec"]}
    classes = client.get("/api/panels/genie/classes", headers=headers).json()
    assert classes["decisions"] == ["fix", "backlog", "discard"]
    for read in ("genie/classes", "models/list", "quality/grid"):
        reply = client.get(f"/api/panels/{read}", headers=headers)
        assert reply.status_code == 200, reply.text
        assert "writes_off" not in reply.json()
