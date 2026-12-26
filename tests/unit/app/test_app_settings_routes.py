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
    """Tables in memory: an INSERT appends its parameters as a row; a SELECT filters by its named parameters."""

    def __init__(self) -> None:
        self.tables: dict[str, list[dict[str, Any]]] = {}

    def run(self, statement: str, params: Mapping[str, object] | None = None) -> list[dict[str, Any]]:
        values = dict(params or {})
        if statement.startswith("CREATE"):
            return []
        inserted = re.match(r"INSERT INTO (\S+)", statement)
        if inserted:
            self.tables.setdefault(inserted.group(1), []).append(values)
            return []
        found = re.search(r"FROM (\S+)", statement)
        rows = self.tables.get(found.group(1) if found else "", [])
        kept = [dict(r) for r in rows if all(r.get(k) == v for k, v in values.items())]
        newest = re.search(r"ORDER BY `created_at` DESC, `change_id` DESC LIMIT (\d+)", statement)
        if newest:
            kept.sort(key=lambda r: (str(r["created_at"]), str(r["change_id"])), reverse=True)
            kept = kept[: int(newest.group(1))]
        return kept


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
    assert TABLE not in sql.tables
    bare, _ = _client(settings=False)
    assert bare.get(f"/api/settings?monitor=stability&name={DATASET}", headers=_as("vi")).status_code == 404


def test_a_cut_of_the_settings_table_is_said_where_the_settings_are_used(monkeypatch: pytest.MonkeyPatch) -> None:
    client, sql = _client()
    url = f"/api/settings?monitor=stability&name={DATASET}"
    old = client.post("/api/settings/propose", json=_change(_rule(0.1, 0.2)), headers=_as("ana")).json()["change"]
    sql.tables[TABLE][0]["created_at"] = "2026-01-01T00:00:00+00:00"
    client.post("/api/settings/propose", json=_change(_rule(0.2, 0.3)), headers=_as("ana"))
    assert client.get(url, headers=_as("vi")).json()["settings"]["cut"] is None
    preview = client.post("/api/settings/preview", json=_change(_rule(0.1, 0.2)), headers=_as("ana")).json()
    assert preview["settings_cut"] is None

    monkeypatch.setattr(settings_ops, "_LIMIT", 1)
    cut = {"since": NOW, "partial": False}
    read = client.get(url, headers=_as("vi")).json()["settings"]
    assert read["cut"] == cut and len(read["history"]) == 1
    preview = client.post("/api/settings/preview", json=_change(_rule(0.1, 0.2)), headers=_as("ana")).json()
    assert preview["settings_cut"] == cut and preview["direction"] == "relax"
    refused = client.post(
        "/api/settings/approve", json={"change_id": old["change_id"], "reason": "fine"}, headers=_as("bo")
    )
    assert refused.status_code == 400 and f"written since {NOW}" in refused.json()["error"]
    assert len(sql.tables[TABLE]) == 2  # nothing was written


def test_the_preview_says_whether_a_persistence_in_effect_was_found() -> None:
    client, _sql = _client()
    asked = _change(_rule(0.1, 0.2))
    assert client.post("/api/settings/preview", json=asked, headers=_as("ana")).json()["persistence_found"] is False
    policy = {"monitor": "stability", "name": DATASET, "kind": "persistence", "key": "", "body": '{"red": 1}'}
    row = client.post("/api/settings/propose", json={**policy, "reason": "review"}, headers=_as("ana")).json()["change"]
    client.post("/api/settings/approve", json={"change_id": row["change_id"], "reason": "ok"}, headers=_as("bo"))
    assert client.post("/api/settings/preview", json=asked, headers=_as("ana")).json()["persistence_found"] is True
