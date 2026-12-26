"""Under a Databricks App every write that reaches the spec store is refused before the project's launcher starts."""

from __future__ import annotations

import datetime as dt
from dataclasses import replace
from typing import TYPE_CHECKING, Any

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
from tests.unit.portal.test_portal_genie import FakeApi
from tests.unit.portal.test_portal_models import CHURN, SCOPE, fake_client
from tests.unit.portal.test_portal_quality import declaration, project

if TYPE_CHECKING:
    from pathlib import Path

HOST = "127.0.0.1:9000"
BEARER = "a" * 40
ROLES = ("viewer", "operator", "approver")
#: One body every Tasks write accepts, so no write is listed by hand.
TASK_BODY = {"spec": "9", "before": "8", "version": "x", "title": "t", "problem": "p", "text": "n"}
CAPTURES = {
    "models/review": {"name": CHURN},
    "quality/gap-spec": {"dimension": "traceability"},
    "genie/triage": {"space": "s1", "conversation": "c1", "message": "m2", "class": "join", "decision": "fix"},
}
#: A launcher that only records that it was started.
LAUNCHER = """import pathlib, sys
with pathlib.Path(__file__).with_name("started").open("a") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")
print('{"ok": true, "id": 1, "specs": [], "ready": {"ok": true}}')
"""


def _project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("QUENCHING_CQ", raising=False)
    root = project(tmp_path)
    launcher = root / ".agents" / "quenching" / "bin" / "cq"
    launcher.parent.mkdir(parents=True)
    launcher.write_text(LAUNCHER)
    (launcher.parent / "cq.cmd").write_text(f'@python "{launcher}" %*\n')
    return root


def _started(root: Path) -> bool:
    return (root / ".agents" / "quenching" / "bin" / "started").exists()


def _client(root: Path, role: str, *, app_mode: bool) -> tuple[TestClient, dict[str, str]]:
    """Return the portal over the four panels that write to the spec store, each on its default work source."""
    registry = Registry([
        Tasks(),
        Genie(api=FakeApi()),
        Models(StoreRegistry(ModelStore(fake_client())), lambda _ctx: None),
        Quality(today=lambda: dt.date(2026, 12, 5)),
    ])  # fmt: skip
    tables = {
        "models": {"scopes": [SCOPE]},
        "quality": declaration(),
        "genie": {"triage_path": str(root / "triage.jsonl")},
    }
    config = replace(PortalConfig(profile="explicit", warehouse="w"), tables=tables)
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
@pytest.mark.parametrize("route", [*(f"tasks/{name}" for name in sorted(TASKS.writes())), *CAPTURES])
def test_the_app_refuses_the_write_before_the_launcher_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str, role: str
) -> None:
    root = _project(tmp_path, monkeypatch)
    client, headers = _client(root, role, app_mode=True)
    reply = _post(client, headers, route, CAPTURES.get(route, TASK_BODY))
    assert reply.status_code == 403, reply.text
    assert not _started(root)
    assert not (root / "triage.jsonl").exists()


@pytest.mark.parametrize("route", [*(f"tasks/{name}" for name in sorted(TASKS.writes())), *CAPTURES])
def test_a_local_portal_still_sends_the_write_to_the_launcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    root = _project(tmp_path, monkeypatch)
    client, headers = _client(root, "approver", app_mode=False)
    _post(client, headers, route, CAPTURES.get(route, TASK_BODY))
    assert _started(root)
