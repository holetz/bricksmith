"""The writes of the Tasks panel through the portal's routes: over the project's real launcher and a made store."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

import pytest
from starlette.testclient import TestClient

from bricksmith.app.cache import ReadCache
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.panels.tasks import Tasks
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import create_portal
from bricksmith.portal.session import Session
from bricksmith.portal.work.cli import QuenchingCliSource
from tests.fixtures.portal_work import made_store, store_template  # noqa: F401 - fixtures

if TYPE_CHECKING:
    from pathlib import Path

    from tests.fixtures.portal_work import MadeStore

HOST, TOKEN = "127.0.0.1:9000", "t" * 40
SECRET = "ghp_" + "abcdefghijklmnopqrstuvwxyz0123456789"


def portal(store: MadeStore, *, old: bool = False, timeout: float = 60) -> TestClient:
    work = QuenchingCliSource(store.root, launcher=store.old_launcher if old else store.launcher, timeout=timeout)

    class Point:
        name = "tasks"

        def load(self) -> Tasks:
            return Tasks(work)

    app = create_portal(Registry.load(builtins=(), plugins=[Point()]), project=store.root, config=PortalConfig(),
                        allowed_hosts=(HOST,), session=Session(TOKEN), cache=ReadCache())  # fmt: skip
    return TestClient(app, base_url=f"http://{HOST}", headers={"authorization": f"Bearer {TOKEN}"})


def send(client: TestClient, name: str, **body: object) -> tuple[int, dict[str, Any]]:
    answer = client.post(f"/api/panels/tasks/{name}", json=body)
    return answer.status_code, answer.json()


def page(client: TestClient, spec: str, *, press: str = "") -> dict[str, Any]:
    headers = {"x-read-again": press} if press else {}
    return client.get(f"/api/panels/tasks/spec?id={spec}", headers=headers).json()


def test_the_page_carries_the_version_and_a_changed_spec_is_refused(made_store: MadeStore) -> None:  # noqa: F811
    client, spec = portal(made_store), made_store.first
    shown = page(client, spec)
    assert (shown["ready"], shown["can_approve"], "approve_how" in shown) == (True, True, False)
    made_store.cq("section", spec, "Risks", "--write", stdin="Fire.\n")
    status, answer = send(client, "approve", spec=spec, version=shown["version"], form_key="a")
    assert status == 409
    assert answer["error"].startswith(f"#{spec} changed after you read it (Risks). Nothing was approved")
    now = page(client, spec, press="p1")
    assert now["version"] != shown["version"]
    assert send(client, "approve", spec=spec, version=now["version"], form_key="b") == (200, {"ok": True, "spec": spec})
    assert send(client, "approve", spec=spec, version=now["version"], form_key="b") == (200, {"ok": True, "spec": spec})
    assert send(client, "approve", spec=spec, version=now["version"], form_key="c")[0] == 409
    assert send(client, "approve", spec=spec)[1]["error"].startswith("This page does not say which text")


def test_a_form_sent_twice_or_at_once_creates_one_spec(made_store: MadeStore) -> None:  # noqa: F811
    client = portal(made_store)
    form = {"title": "Dry the seeds", "problem": "They are wet.", "form_key": "k1"}
    with ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(lambda _: send(client, "capture", **form), range(4)))
    assert answers == [(200, {"ok": True, "spec": "2"})] * 4
    assert send(client, "capture", **form) == answers[0]
    status, answer = send(client, "capture", **{**form, "problem": "They are dry."})
    assert (status, "already sent with another text" in answer["error"]) == (409, True)
    assert made_store.titles() == ["Sort the seeds", "Dry the seeds"]
    assert send(client, "capture", **{**form, "form_key": "k2"}) == (200, {"ok": True, "spec": "3"})


def test_a_refused_capture_can_be_corrected_in_the_same_form(made_store: MadeStore) -> None:  # noqa: F811
    client = portal(made_store)
    status, answer = send(client, "capture", title="Seeds", problem=f"use {SECRET}", form_key="k")
    assert status == 422
    assert answer["error"].startswith("The problem has what looks like a secret")
    assert SECRET not in answer["error"]
    assert send(client, "capture", title="Seeds", problem="  \n", form_key="k") == (
        422, {"error": "problem is required"},
    )  # fmt: skip
    assert made_store.titles() == ["Sort the seeds"]
    assert send(client, "capture", title="Seeds", problem="Wet.", form_key="k")[0] == 200


def test_a_launcher_cut_off_is_not_said_to_have_written_nothing(made_store: MadeStore) -> None:  # noqa: F811
    client = portal(made_store, timeout=0.01)
    form = {"title": "Seeds", "problem": "Wet.", "form_key": "k"}
    first = send(client, "capture", **form)
    assert (first[0], first[1]["error"][:43]) == (504, "It is not known whether this was written (w")
    assert send(client, "capture", **form) == first


def test_a_move_the_ranking_does_not_honour_is_refused_with_the_reason(made_store: MadeStore) -> None:  # noqa: F811
    made_store.ready("Second")
    made_store.cq("service", "2", "expedite")
    client = portal(made_store)
    version = client.get("/api/panels/tasks/board").json()["version"]
    status, answer = send(client, "rank", spec="1", before="2", version=version, form_key="m")
    assert (status, answer["error"][:77]) == (
        422, "#1 cannot pass #2. The ranking goes by class of service before the rank: #1 i",
    )  # fmt: skip


@pytest.mark.parametrize("old", [False, True], ids=["roles", "no-roles"])
def test_an_agents_portal_shows_the_command_and_approves_nothing(
    made_store: MadeStore,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    *,
    old: bool,
) -> None:
    monkeypatch.setenv("QUENCHING_AGENT", "1")
    client, spec = portal(made_store, old=old), made_store.first
    shown = page(client, spec)
    command = f"cq specs record {spec} approved --set by=human"
    # a launcher that cannot say who runs it leaves the button, and the refusal says the same words
    assert (shown["can_approve"], shown.get("approve_cli")) == ((True, None) if old else (False, command))
    status, answer = send(client, "approve", spec=spec, version=shown["version"], form_key="k")
    assert (status, answer["error"].endswith(command)) == (403, True)
    assert made_store.cq("status", spec)["records"]["approved"] is None


def test_a_key_that_is_no_key_is_refused(tmp_path: Path) -> None:
    from tests.unit.portal.test_portal_tasks import FakeWork, _ctx  # noqa: PLC0415

    work: Any = FakeWork()
    run = Tasks(work).writes()["note"].run
    for key in ("", "k" * 101, 7, ["k"]):
        with pytest.raises(Exception, match="form_key is a text"):
            run(_ctx(tmp_path), {"spec": "12", "text": "x", "form_key": key})
    assert work.calls == []
