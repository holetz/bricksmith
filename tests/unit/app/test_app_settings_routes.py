"""Settings through the app over a stored fake warehouse: read, preview, propose, four-eyes approval and conflicts."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from starlette.testclient import TestClient

from bricksmith.app.access import Access
from bricksmith.app.server import TOKEN_HEADER, create_app
from bricksmith.monitor import settings_ops
from bricksmith.monitor.model.ops import ModelOperations
from bricksmith.monitor.settings import APPLIED, APPROVED, PROPOSED, REJECTED
from bricksmith.monitor.settings_ops import SettingsOperations
from bricksmith.monitor.stability.ops import Operations
from tests.fixtures.settings_table import SettingsTable, change

if TYPE_CHECKING:
    from collections.abc import Mapping

    import pytest

HOST = "localhost:8765"
NOW = "2026-02-01T00:00:00+00:00"
TABLE = "main.mon.monitoring_settings"
DATASET = "main.sales.orders"
GROUPS = {"tok-ana": ["ops"], "tok-bo": ["approvers"], "tok-cy": ["approvers"], "tok-vi": ["readers"]}
ROLES = {"viewer": ("readers",), "operator": ("ops",), "approver": ("approvers",)}


def _as(name: str) -> dict[str, str]:
    return {"x-forwarded-email": f"{name}@example.com", TOKEN_HEADER: f"tok-{name}"}


def _rule(green: float, red: float) -> str:
    return json.dumps({"id": "amount-psi", "metric": "psi", "column": "amount", "limits": {"green": green, "red": red}})


class _Warehouse:
    """Tables in memory: the settings one runs its real statements; any other answers all the rows a test put in it."""

    def __init__(self) -> None:
        self.settings = SettingsTable()
        self.tables: dict[str, list[dict[str, Any]]] = {TABLE: self.settings.rows}

    def run(self, statement: str, params: Mapping[str, object] | None = None) -> list[dict[str, Any]]:
        if TABLE in statement:
            return self.settings.run(statement, params)
        found = re.search(r"FROM (\S+)", statement)
        return [dict(r) for r in self.tables.get(found.group(1) if found else "", [])]


def _client(*, settings: bool = True) -> tuple[TestClient, _Warehouse]:
    sql = _Warehouse()
    monitors = {"stability": Operations(sql, "main.mon", now=lambda: NOW), "model": ModelOperations(sql, "main.mon")}
    table = SettingsOperations(sql, TABLE)
    app = create_app(
        lambda _t: monitors, allowed_hosts=(HOST,), clock=lambda: NOW, on_behalf_of=True,
        access=Access(ROLES, groups_for=lambda token: GROUPS.get(token or "", [])),
        settings_for=(lambda _t: table) if settings else None,
    )  # fmt: skip
    return TestClient(app, base_url=f"http://{HOST}"), sql


def _change(body: str, **extra: str) -> dict[str, str]:
    return {"monitor": "stability", "name": DATASET, "kind": "rule", "key": "amount-psi", "body": body,
            "reason": "review", **extra}  # fmt: skip


def test_a_relaxing_change_waits_for_a_second_person_and_the_author_cannot_approve_it() -> None:
    client, sql = _client()
    proposed = client.post("/api/settings/propose", json=_change(_rule(0.1, 0.2)), headers=_as("ana"))
    assert proposed.status_code == 200, proposed.text
    row = proposed.json()["change"]
    assert row["state"] == PROPOSED and row["author"] == "ana@example.com" and row["body"]["id"] == "amount-psi"
    read = client.get(f"/api/settings?monitor=stability&name={DATASET}", headers=_as("vi")).json()["settings"]
    assert read["effective"] == [] and [p["change_id"] for p in read["pending"]] == [row["change_id"]]

    decision = {"change_id": row["change_id"], "reason": "fine"}
    assert client.post("/api/settings/approve", json=decision, headers=_as("ana")).status_code == 403
    approved = client.post("/api/settings/approve", json=decision, headers=_as("bo"))
    assert approved.status_code == 200, approved.text
    assert approved.json()["change"]["state"] == APPROVED and len(sql.tables[TABLE]) == 2
    read = client.get(f"/api/settings?monitor=stability&name={DATASET}", headers=_as("vi")).json()["settings"]
    assert read["pending"] == [] and read["effective"][0]["body"] == json.loads(_rule(0.1, 0.2))
    again = client.post("/api/settings/reject", json=decision, headers=_as("cy"))
    assert again.status_code == 400 and "no pending proposal" in again.json()["error"]


def test_an_approver_who_authored_the_proposal_is_refused() -> None:
    client, _sql = _client()
    row = client.post("/api/settings/propose", json=_change(_rule(0.1, 0.2)), headers=_as("bo")).json()["change"]
    refused = client.post(
        "/api/settings/approve", json={"change_id": row["change_id"], "reason": "me"}, headers=_as("bo")
    )
    assert refused.status_code == 403
    rejected = client.post("/api/settings/reject", json={"change_id": row["change_id"], "reason": "no"},
                           headers=_as("cy"))  # fmt: skip
    assert rejected.status_code == 200 and rejected.json()["change"]["state"] == REJECTED


def test_approving_a_proposal_a_newer_change_superseded_is_a_conflict() -> None:
    client, _sql = _client()
    old = client.post("/api/settings/propose", json=_change(_rule(0.1, 0.2)), headers=_as("ana")).json()["change"]
    client.post("/api/settings/propose", json=_change(_rule(0.2, 0.3)), headers=_as("ana"))
    stale = client.post(
        "/api/settings/approve", json={"change_id": old["change_id"], "reason": "ok"}, headers=_as("bo")
    )
    assert stale.status_code == 409 and stale.json()["newer"]["change_id"] != old["change_id"]


def test_the_preview_says_which_periods_it_judged_when_the_series_was_cut() -> None:
    client, sql = _client()
    point = {"dataset": DATASET, "metric": "psi", "column": "amount", "segment": "", "value": 0.07, "status": "green"}
    newest = [{**point, "period": "2026-01"}]
    sql.tables["main.mon.stability_series"] = newest
    asked = _change(_rule(0.05, 0.1))
    assert client.post("/api/settings/preview", json=asked, headers=_as("ana")).json()["cut"] is None
    sql.tables["main.mon.stability_series"] = [*newest, *({**point, "period": "2025-12"} for _ in range(5000))]
    assessed = client.post("/api/settings/preview", json=asked, headers=_as("ana")).json()
    assert assessed["cut"] == {"since": "2026-01", "partial": False}
    assert {c["period"] for c in assessed["preview"]["changes"]} == {"2026-01"}


class _Older:
    """A project's own operations, written before ``read_series``: it has only the list."""

    def series(self, _name: str, **_filters: str) -> list[dict[str, Any]]:
        return [
            {"period": "2026-01", "metric": "psi", "column": "amount", "segment": "", "value": 0.2, "status": "green"}
        ]


def test_operations_with_no_series_read_are_refused_and_never_previewed_as_no_change() -> None:
    table = SettingsOperations(_Warehouse(), TABLE)
    older: Any = _Older()
    app = create_app(
        lambda _t: {"stability": older}, allowed_hosts=(HOST,), clock=lambda: NOW, on_behalf_of=True,
        access=Access(ROLES, groups_for=lambda token: GROUPS.get(token or "", [])), settings_for=lambda _t: table,
    )  # fmt: skip
    client = TestClient(app, base_url=f"http://{HOST}")
    limits = {"monitor": "model", "kind": "limits", "key": "psi", "body": '{"green": 0.1, "red": 0.2}'}
    changes = [_change(_rule(0.05, 0.1)), {**_change(""), **limits}]
    for asked in changes:  # the model monitor is not served here at all
        found = client.post("/api/settings/preview", json=asked, headers=_as("ana")).json()
        assert found["preview"]["supported"] is False and "could not be read" in found["preview"]["note"], found
        assert "changed" not in found["preview"] and found["direction"]
    owner = {**_change(""), "kind": "notify", "key": "", "body": "true"}
    told = client.post("/api/settings/preview", json=owner, headers=_as("ana")).json()
    assert "colors no result" in told["preview"]["note"]
    read = client.get(f"/api/stability/series?name={DATASET}", headers=_as("ana"))
    assert read.status_code == 501 and "read_series" in read.json()["error"]


def test_a_tightening_change_applies_at_once_and_a_stale_seen_is_a_conflict() -> None:
    client, _sql = _client()
    first = client.post("/api/settings/propose", json=_change(_rule(0.1, 0.2)), headers=_as("ana")).json()["change"]
    client.post("/api/settings/approve", json={"change_id": first["change_id"], "reason": "ok"}, headers=_as("bo"))
    preview = client.post("/api/settings/preview", json=_change(_rule(0.05, 0.1)), headers=_as("ana"))
    assert preview.status_code == 200, preview.text
    assessed = preview.json()
    assert assessed["direction"] == "tighten" and assessed["current"] is not None and assessed["preview"]["supported"]
    stale = client.post("/api/settings/propose", json=_change(_rule(0.05, 0.1), seen="old"), headers=_as("ana"))
    assert stale.status_code == 409 and "newer" in stale.json()
    fresh = client.post("/api/settings/propose", json=_change(_rule(0.05, 0.1), seen=assessed["seen"]),
                        headers=_as("ana"))  # fmt: skip
    assert fresh.status_code == 200 and fresh.json()["change"]["state"] == APPLIED
    assert fresh.json()["diff"]


def test_roles_bad_bodies_and_an_unconfigured_table_are_refused() -> None:
    client, sql = _client()
    assert client.post("/api/settings/propose", json=_change(_rule(0.1, 0.2)), headers=_as("vi")).status_code == 403
    assert client.post("/api/settings/propose", json=_change("{not json"), headers=_as("ana")).status_code == 400
    invalid = client.post("/api/settings/propose", json=_change('{"metric": "psi"}'), headers=_as("ana"))
    assert invalid.status_code == 400
    assert (
        client.post("/api/settings/propose", json=_change(_rule(0.1, 0.2), reason=""), headers=_as("ana")).status_code
        == 400
    )
    assert client.get("/api/settings?monitor=nope&name=x", headers=_as("vi")).status_code == 400
    assert sql.tables[TABLE] == []
    bare, _ = _client(settings=False)
    assert bare.get(f"/api/settings?monitor=stability&name={DATASET}", headers=_as("vi")).status_code == 404


def _held(*rows: dict[str, Any]) -> tuple[TestClient, _Warehouse]:
    client, sql = _client()
    sql.tables[TABLE].extend(rows)
    return client, sql


WHO = ("stability", DATASET)
URL = f"/api/settings?monitor=stability&name={DATASET}"


def _noise(count: int) -> list[dict[str, Any]]:
    """Return ``count`` proposals of one parameter with their rejections, all newer than January."""
    rows = []
    for number in range(count):
        asked = change(WHO, "noise", PROPOSED, f"2026-01-{number + 10}")
        rows += [asked, change(WHO, "noise", REJECTED, f"2026-01-{number + 10}", of=asked["change_id"])]
    return rows


def test_a_long_table_still_knows_what_applies_what_waits_and_approves_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings_ops, "_LIMIT", 4)
    applied = change(WHO, "amount-psi", APPLIED, "2026-01-01", body=json.loads(_rule(0.1, 0.3)))
    waiting = change(WHO, "old", PROPOSED, "2026-01-02")
    client, sql = _held(applied, waiting, *_noise(6))
    read = client.get(URL, headers=_as("vi")).json()["settings"]
    assert [r["change_id"] for r in read["effective"]] == [applied["change_id"]]
    assert [r["change_id"] for r in read["pending"]] == [waiting["change_id"]]
    assert (read["cut"], read["effective_cut"], read["pending_cut"]) == (None, None, None)
    assert len(read["history"]) == 4 and read["history_cut"] == {
        "since": "2026-01-14T10:00:00+00:00", "partial": False}  # fmt: skip

    asked = _change(_rule(0.05, 0.1))
    preview = client.post("/api/settings/preview", json=asked, headers=_as("ana")).json()
    assert preview["current"]["change_id"] == preview["seen"] == applied["change_id"]
    assert preview["settings_cut"] is None and preview["direction"] == "tighten"
    stale = client.post("/api/settings/propose", json={**asked, "seen": ""}, headers=_as("ana"))
    assert stale.status_code == 409 and stale.json()["newer"]["change_id"] == applied["change_id"]
    done = client.post("/api/settings/propose", json={**asked, "seen": preview["seen"]}, headers=_as("ana")).json()
    assert done["change"]["state"] == APPLIED and {d["field"] for d in done["diff"]} >= {"limits.red"}

    decision = {"change_id": waiting["change_id"], "reason": "fine"}
    approved = client.post("/api/settings/approve", json=decision, headers=_as("bo"))
    assert approved.status_code == 200 and sql.tables[TABLE][-1]["refers_to"] == waiting["change_id"]


def test_an_old_proposal_is_not_approved_over_a_newer_change_of_a_long_table(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings_ops, "_LIMIT", 2)
    old, newer = change(WHO, "old", PROPOSED, "2026-01-02"), change(WHO, "old", PROPOSED, "2026-01-03", red=0.7)
    client, sql = _held(old, newer, *_noise(4))
    decision = {"change_id": old["change_id"], "reason": "fine"}
    refused = client.post("/api/settings/approve", json=decision, headers=_as("bo"))
    assert refused.status_code == 409 and refused.json()["newer"]["change_id"] == newer["change_id"]
    assert client.post("/api/settings/reject", json=decision, headers=_as("bo")).status_code == 200
    assert len(sql.tables[TABLE]) == 11


def test_the_bound_of_each_read_is_said_of_that_read(monkeypatch: pytest.MonkeyPatch) -> None:
    applied = [change(WHO, f"a{day}", APPLIED, f"2026-01-0{day}") for day in (1, 2)]
    proposed = [change(WHO, f"p{day}", PROPOSED, f"2026-01-0{day}") for day in (4, 5)]
    at = {r["change_id"]: {"since": r["created_at"], "partial": False} for r in applied + proposed}
    monkeypatch.setattr(settings_ops, "_LIMIT", 1)

    def cuts(*rows: dict[str, Any]) -> list[Any]:
        client, _sql = _held(*rows)
        read = client.get(URL, headers=_as("vi")).json()["settings"]
        preview = client.post("/api/settings/preview", json=_change(_rule(0.1, 0.2)), headers=_as("ana")).json()
        return [read["cut"], read["effective_cut"], read["pending_cut"], read["history_cut"], preview["settings_cut"]]

    first, last = at[applied[1]["change_id"]], at[proposed[1]["change_id"]]
    assert cuts(applied[0]) == [None] * 5
    assert cuts(*applied) == [first, first, None, first, first]
    assert cuts(applied[0], *proposed) == [last, None, last, last, None]
    assert cuts(*applied, *proposed) == [last, first, last, last, first]  # the later of the two holds for both


def test_the_history_lists_two_hundred_changes_and_says_so_past_them() -> None:
    rows = [{**change(WHO, "a", APPLIED, "2026-01-01"), "change_id": f"c{n:03d}",
             "created_at": f"2026-01-01T10:{n // 60:02d}:{n % 60:02d}+00:00"} for n in range(201)]  # fmt: skip
    client, sql = _held(*rows[:200])
    read = client.get(URL, headers=_as("vi")).json()["settings"]
    assert len(read["history"]) == 200 and read["history_cut"] is None
    sql.tables[TABLE].append(rows[200])
    read = client.get(URL, headers=_as("vi")).json()["settings"]
    assert [r["change_id"] for r in read["history"]] == [f"c{n:03d}" for n in range(200, 0, -1)]
    assert read["history_cut"] == {"since": rows[1]["created_at"], "partial": False} and read["cut"] is None


def test_the_history_lists_the_newest_two_hundred_rows_whatever_their_instant() -> None:
    def row(number: int, at: str) -> dict[str, Any]:
        return {**change(WHO, "a", APPLIED, "2026-01-01"), "change_id": f"c{number:03d}", "created_at": at}

    together = "2026-01-02T00:00:00+00:00"
    rows = [row(n, together if n < 150 else f"2026-01-03T10:{n // 60:02d}:{n % 60:02d}+00:00") for n in range(220)]
    client, sql = _held(*rows)
    read = client.get(URL, headers=_as("vi")).json()["settings"]
    assert [r["change_id"] for r in read["history"]] == [f"c{n:03d}" for n in range(219, 19, -1)]
    assert read["history_cut"] == {"since": together, "partial": True}
    sql.tables[TABLE][:] = rows[:150]  # fewer than the bound, all at one instant
    read = client.get(URL, headers=_as("vi")).json()["settings"]
    assert len(read["history"]) == 150 and read["history_cut"] is None


def test_a_change_written_between_the_reads_of_one_request_never_passes_unseen(monkeypatch: pytest.MonkeyPatch) -> None:
    applied = change(WHO, "amount-psi", APPLIED, "2026-01-01")
    between = change(WHO, "amount-psi", APPLIED, "2026-01-02", red=0.4)
    asked = _change(_rule(0.05, 0.1))
    client, sql = _held(applied)
    real = sql.settings.run

    def racing(statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401
        found = real(statement, params)
        if between not in sql.tables[TABLE]:
            sql.tables[TABLE].append(between)  # somebody else writes right after the first statement
        return found

    monkeypatch.setattr(sql.settings, "run", racing)
    preview = client.post("/api/settings/preview", json=asked, headers=_as("ana")).json()
    assert preview["seen"] == applied["change_id"]  # what was shown may be older or newer: the write asks again
    late = client.post("/api/settings/propose", json={**asked, "seen": preview["seen"]}, headers=_as("ana"))
    assert late.status_code == 409
    sql.tables[TABLE].remove(between)
    raced = client.post("/api/settings/propose", json={**asked, "seen": applied["change_id"]}, headers=_as("ana"))
    assert raced.status_code == 409 and sql.tables[TABLE] == [applied, between]


def test_the_preview_says_whether_a_persistence_in_effect_was_found() -> None:
    client, _sql = _client()
    asked = _change(_rule(0.1, 0.2))
    assert client.post("/api/settings/preview", json=asked, headers=_as("ana")).json()["persistence_found"] is False
    policy = {"monitor": "stability", "name": DATASET, "kind": "persistence", "key": "", "body": '{"red": 1}'}
    row = client.post("/api/settings/propose", json={**policy, "reason": "review"}, headers=_as("ana")).json()["change"]
    client.post("/api/settings/approve", json={"change_id": row["change_id"], "reason": "ok"}, headers=_as("bo"))
    assert client.post("/api/settings/preview", json=asked, headers=_as("ana")).json()["persistence_found"] is True
