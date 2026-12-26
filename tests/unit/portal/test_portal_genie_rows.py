"""Who sees the text of a triage row: in a Databricks App only the person who recorded it, on loopback everyone."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any, cast

import pytest
from starlette.testclient import TestClient

from bricksmith.app.cache import ReadCache
from bricksmith.portal.assistant import Assistant
from bricksmith.portal.config import PortalConfig
from bricksmith.portal.genie.triage import HIDDEN, TriageStore, make_row
from bricksmith.portal.panels.genie import Genie
from bricksmith.portal.registry import Registry
from bricksmith.portal.server import EMAIL_HEADER, TOKEN_HEADER, create_portal
from bricksmith.portal.session import Session
from tests.unit.portal.test_portal_genie import FakeApi
from tests.unit.portal.test_portal_summaries import settle

if TYPE_CHECKING:
    from pathlib import Path

HOST = "127.0.0.1:9000"
BEARER = "g" * 40
ANA, BO = "ana@example.com", "bo@example.com"
TEXTS = {"question": "SECRET-question", "sql": "SECRET-sql", "instruction": "SECRET-line", "note": "SECRET-note"}
FACTS = {"space": "s1", "conversation": "c1", "message": "m2", "class": "join", "decision": "backlog", "spec": ""}
QUERY = "?space=s1&conversation=c1"


def _store(tmp_path: Path) -> TriageStore:
    return TriageStore(tmp_path / "triage.jsonl")


def _row(by: str) -> dict[str, Any]:
    ids = {"space": "s1", "conversation": "c1", "message": "m2", "spec": ""}
    return make_row(**ids, **TEXTS, cls="join", decision="backlog", by=by)


def _portal(tmp_path: Path, *, app_mode: bool = True) -> TestClient:
    config = PortalConfig(tables={"genie": {"triage_path": str(_store(tmp_path).path)}})
    mode: dict[str, Any] = {"on_behalf_of": True} if app_mode else {"session": Session(BEARER)}
    app = create_portal(
        Registry([Genie(api=FakeApi())]), project=tmp_path, config=config, allowed_hosts=(HOST,), cache=ReadCache(),
        **mode,
    )  # fmt: skip
    cast("Any", app).state.portal.summaries.wait_for = settle(0)
    return TestClient(app, base_url=f"http://{HOST}")


def _headers(who: str) -> dict[str, str]:
    return {TOKEN_HEADER: f"token of {who}", EMAIL_HEADER: who, "authorization": f"Bearer {BEARER}"}


def _tool(client: TestClient, who: str, read: str) -> str:
    """Return what the assistant's model is given for ``who``."""
    portal = cast("Any", client.app).state.portal
    ctx = portal.context(portal.access.identity(who, "t", on_behalf_of=True), "t")
    query = {"space": "s1", "conversation": "c1"}
    return Assistant(portal).run_tool({"panel": "genie", "read": read, "query": query}, ctx)


def _everything(client: TestClient, who: str) -> dict[str, str]:
    """Return the text of every answer that ``who`` can get: each route and each read, by HTTP and by the assistant."""
    reads = sorted(Genie().reads())
    routes = [f"/api/panels/genie/{name}{QUERY}" for name in reads]
    routes += ["/api/panels", "/api/summary", "/api/inbox", "/api/find", "/api/account"]
    found = {route: client.get(route, headers=_headers(who)) for route in routes}
    assert {route: reply.status_code for route, reply in found.items() if reply.status_code != 200} == {}
    return {**{route: r.text for route, r in found.items()}, **{f"tool {n}": _tool(client, who, n) for n in reads}}


def _with_text(answers: dict[str, str]) -> list[str]:
    return [route for route, text in answers.items() if "SECRET" in text]


#: Where the person who recorded a row reads its texts; no other answer carries them.
OWN = [f"/api/panels/genie/messages{QUERY}", f"/api/panels/genie/triage{QUERY}", "/api/inbox",
       "tool messages", "tool triage"]  # fmt: skip


def test_only_the_person_who_recorded_a_row_gets_its_text(tmp_path: Path) -> None:
    _store(tmp_path).append(_row(ANA))
    client = _portal(tmp_path)
    assert _with_text(_everything(client, ANA)) == OWN
    assert _with_text(_everything(client, BO)) == []
    assert _with_text(_everything(client, ANA)) == OWN  # and again from the cache


def test_two_people_at_once_each_get_their_own_view(tmp_path: Path) -> None:
    _store(tmp_path).append(_row(ANA))
    client = _portal(tmp_path)
    with ThreadPoolExecutor(8) as pool:
        found = list(pool.map(lambda who: (who, _with_text(_everything(client, who))), [ANA, BO] * 8))
    assert [seen for who, seen in found if who == ANA] == [OWN] * 8
    assert [seen for who, seen in found if who == BO] == [[]] * 8


def test_a_hidden_row_keeps_its_facts_and_says_why(tmp_path: Path) -> None:
    row = _store(tmp_path).append(_row(ANA))
    client = _portal(tmp_path)
    [shown] = client.get("/api/panels/genie/triage", headers=_headers(BO)).json()["rows"]
    assert shown == {**FACTS, "at": row["at"], "by": ANA, **dict.fromkeys(TEXTS, HIDDEN), "hidden": True}
    messages = client.get(f"/api/panels/genie/messages{QUERY}", headers=_headers(BO)).json()["messages"]
    assert [m["triage"] for m in messages] == [None, shown, None]
    assert [m["needs_triage"] for m in messages] == [False, False, True]
    [item] = client.get("/api/inbox", headers=_headers(BO)).json()["items"]
    assert item["title"] == "Genie join: message m2 (text hidden: another person recorded it)"
    [mine] = client.get("/api/inbox", headers=_headers(ANA)).json()["items"]
    assert mine == {**item, "title": "Genie join: SECRET-question"}


@pytest.mark.parametrize("by", [None, "", "local", "ANA@example.com", "ana@example.com ", [ANA], {"email": ANA}, 7])
@pytest.mark.parametrize("missing", [False, True])
def test_a_row_with_an_author_nobody_can_match_shows_no_text(tmp_path: Path, by: object, *, missing: bool) -> None:
    row = {**_row(ANA), "by": by, "answer": "SECRET in a key this version does not write"}
    if missing:
        del row["by"]
    _store(tmp_path).append(row)
    client = _portal(tmp_path)
    assert _with_text(_everything(client, ANA)) == []
    assert _with_text(_everything(client, BO)) == []


def test_the_summary_counts_the_same_for_everyone(tmp_path: Path) -> None:
    _store(tmp_path).append(_row(ANA))
    client = _portal(tmp_path)
    for who in (ANA, BO):
        [panel] = client.get("/api/panels", headers=_headers(who)).json()["panels"]
        assert (panel["summary"]["waiting"], panel["summary"]["text"]) == (1, "1 triaged · 1 in the backlog")


def test_a_new_triage_of_a_hidden_row_is_the_new_persons_own(tmp_path: Path) -> None:
    _store(tmp_path).append(_row(ANA))
    client = _portal(tmp_path)
    body = {**FACTS, "note": "from bo"}
    done = client.post("/api/panels/genie/triage", headers=_headers(BO), json=body).json()["row"]
    assert (done["by"], done["note"], done["question"]) == (BO, "from bo", "")
    [newest, older] = client.get("/api/panels/genie/triage", headers=_headers(ANA)).json()["rows"]
    assert (newest["note"], older["note"]) == (HIDDEN, "SECRET-note")
    assert [r["note"] for r in _store(tmp_path).rows()] == ["SECRET-note", "from bo"]


def test_on_loopback_every_row_shows_its_text(tmp_path: Path) -> None:
    rows = [_store(tmp_path).append(_row(by)) for by in (ANA, "")]
    client = _portal(tmp_path, app_mode=False)
    assert client.get("/api/panels/genie/triage", headers=_headers(BO)).json()["rows"] == rows[::-1]
    [item] = client.get("/api/inbox", headers=_headers(BO)).json()["items"]
    assert item["title"] == "Genie join: SECRET-question"
