"""Write-back through the app over a stored fake warehouse: the verbs' rows, repeats, versions, bulk, overlay, jobs."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

import re
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from starlette.testclient import TestClient

from bricksmith.app.server import create_app
from bricksmith.app.writeback import Policy
from bricksmith.monitor.actions import RESOLUTIONS, action_row
from bricksmith.monitor.model.ops import ModelOperations
from bricksmith.monitor.stability.marks import mark_row
from bricksmith.monitor.stability.ops import Operations

if TYPE_CHECKING:
    from collections.abc import Mapping

HOST = "localhost:8765"
NOW = "2026-02-01T00:00:00+00:00"
WHO = {"x-forwarded-email": "bo@example.com"}
OTHER = {"x-forwarded-email": "cy@example.com"}
STABILITY_ACTIONS = "main.mon.stability_actions"
MODEL_ACTIONS = "main.mon.model_monitoring_actions"


class _Warehouse:
    """Tables in memory: an INSERT appends its parameters as a row; a SELECT filters by its named parameters."""

    def __init__(self) -> None:
        self.tables: dict[str, list[dict[str, Any]]] = {}

    def run(self, statement: str, params: Mapping[str, object] | None = None) -> list[dict[str, Any]]:
        values = dict(params or {})
        inserted = re.match(r"INSERT INTO (\S+)", statement)
        if inserted:
            self.tables.setdefault(inserted.group(1), []).append(values)
            return []
        found = re.search(r"FROM ([\w.]+)", statement)
        rows = self.tables.get(found.group(1) if found else "", [])
        return [dict(r) for r in rows if all(r.get(k) == v for k, v in values.items())]

    def rows(self, table: str) -> list[dict[str, Any]]:
        return self.tables.get(table, [])


class _Jobs:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def run_now(self, **kwargs: Any) -> SimpleNamespace:  # noqa: ANN401
        self.calls.append(kwargs)
        return SimpleNamespace(run_id=9)


def _client(**kwargs: Any) -> tuple[TestClient, _Warehouse, _Jobs]:  # noqa: ANN401
    sql, jobs = _Warehouse(), _Jobs()
    monitors = {
        "stability": Operations(sql, "main.mon", jobs=jobs, now=lambda: NOW),
        "model": ModelOperations(sql, "main.mon", jobs=jobs, now=lambda: NOW),
    }
    app = create_app(lambda _t: monitors, allowed_hosts=(HOST,), clock=lambda: NOW, **kwargs)
    return TestClient(app, base_url=f"http://{HOST}"), sql, jobs


def test_an_ignore_is_the_row_the_verb_builds_for_both_monitors() -> None:
    client, sql, _ = _client()
    ignore = {"name": "orders", "alert_id": "a1", "action": "ignore", "reason": "known", "days": "7"}
    assert client.post("/api/stability/action", json=ignore, headers=WHO).is_success
    assert sql.rows(STABILITY_ACTIONS) == [
        action_row(
            entity="dataset", name="orders", alert_id="a1", action="risk_accepted", reason="known",
            author="bo@example.com", created_at=NOW, valid_until="2026-02-08", resolutions=RESOLUTIONS,
        )
    ]  # fmt: skip
    model = {"name": "churn", "alert_id": "m1", "action": "ignore", "reason": "known", "valid_until": "2026-03-01"}
    assert client.post("/api/model/action", json=model, headers=WHO).is_success
    assert sql.rows(MODEL_ACTIONS) == [
        action_row(
            entity="model", name="churn", alert_id="m1", action="risk_accepted", reason="known",
            author="bo@example.com", created_at=NOW, valid_until="2026-03-01",
        )
    ]  # fmt: skip


def test_an_acceptance_without_an_end_date_or_past_the_window_is_refused_and_writes_nothing() -> None:
    client, sql, _ = _client(policy=Policy(ignore_days=3, ignore_max_days=30))
    base = {"name": "orders", "alert_id": "a1", "reason": "known"}
    missing = client.post("/api/stability/action", json={**base, "action": "ignore"}, headers=WHO)
    assert missing.status_code == 400 and "end date" in missing.json()["error"]
    too_far = {**base, "action": "risk_accepted", "valid_until": "2026-03-04"}
    assert "at most 30 days" in client.post("/api/stability/action", json=too_far, headers=WHO).json()["error"]
    snooze = {**base, "action": "snooze", "days": "4"}
    assert client.post("/api/stability/action", json=snooze, headers=WHO).status_code == 400
    assert sql.rows(STABILITY_ACTIONS) == []
    assert client.post("/api/stability/action", json={**snooze, "days": "2"}, headers=WHO).is_success
    assert sql.rows(STABILITY_ACTIONS)[0]["reason"] == "snooze: known"
    assert client.get("/api/policy").json()["policy"] == {
        "today": "2026-02-01", "ignore_days": 3, "ignore_max_days": 30, "snooze_max_days": 3,
        "ignore_until": "2026-02-04", "resolutions": {"stability": list(RESOLUTIONS), "model": []},
    }  # fmt: skip


def test_a_repeated_click_is_one_row_and_a_stale_version_is_refused_with_the_newer_row() -> None:
    client, sql, _ = _client()
    first = {"name": "churn", "alert_id": "m1", "action": "analysis", "reason": "looking", "seen": ""}
    row = client.post("/api/model/action", json=first, headers=WHO).json()["action"]
    again = client.post("/api/model/action", json=first, headers=WHO).json()
    assert again == {"action": row, "duplicate": True} and len(sql.rows(MODEL_ACTIONS)) == 1
    stale = {**first, "action": "closed", "reason": "done"}  # another user still saw no decision
    refused = client.post("/api/model/action", json=stale, headers=OTHER)
    assert refused.status_code == 409 and refused.json()["newer"]["action_id"] == row["action_id"]
    assert len(sql.rows(MODEL_ACTIONS)) == 1
    current = client.post("/api/model/action", json={**stale, "seen": row["action_id"]}, headers=OTHER)
    assert current.is_success and len(sql.rows(MODEL_ACTIONS)) == 2


def test_a_bulk_decision_checks_every_target_before_writing_and_signs_each_row() -> None:
    client, sql, _ = _client()
    decision = {"action": "closed", "resolution": "fixed", "reason": "deploy", "author": "boss@example.com"}
    targets = [{"name": "orders", "alert_id": "a1"}, {"name": "orders", "alert_id": "a2", "seen": ""}]
    bad = client.post("/api/stability/actions", json={"decision": decision, "targets": [*targets, {"name": "x"}]},
                      headers=WHO)  # fmt: skip
    assert bad.status_code == 400 and "target 3" in bad.json()["error"] and sql.rows(STABILITY_ACTIONS) == []
    wrong = client.post("/api/stability/actions", json={"decision": {**decision, "resolution": "nope"},
                        "targets": targets}, headers=WHO)  # fmt: skip
    assert wrong.status_code == 400 and sql.rows(STABILITY_ACTIONS) == []
    done = client.post("/api/stability/actions", json={"decision": decision, "targets": targets}, headers=WHO).json()
    assert [r["alert_id"] for r in done["actions"]] == ["a1", "a2"] and done["duplicates"] == 0
    assert {r["author"] for r in sql.rows(STABILITY_ACTIONS)} == {"bo@example.com"}
    repeat = client.post("/api/stability/actions", json={"decision": decision, "targets": targets}, headers=WHO)
    assert repeat.json() == {"actions": [], "duplicates": 2} and len(sql.rows(STABILITY_ACTIONS)) == 2
    other = {**decision, "reason": "again"}
    stale = client.post("/api/stability/actions", json={"decision": other, "targets": targets}, headers=OTHER)
    assert stale.status_code == 409 and "target 2" in stale.json()["error"] and len(sql.rows(STABILITY_ACTIONS)) == 2
    many = [{"name": "orders", "alert_id": str(n)} for n in range(201)]
    assert client.post("/api/stability/actions", json={"decision": decision, "targets": many},
                       headers=WHO).status_code == 400  # fmt: skip
    assert client.post("/api/stability/actions", json={"targets": targets}, headers=WHO).status_code == 400


def test_a_repeated_mark_is_one_row_and_a_stale_mark_is_refused() -> None:
    client, sql, _ = _client()
    mark = {"name": "orders", "period": "2025-04", "mark": "accepted", "reason": "ok", "seen": ""}
    row = client.post("/api/stability/mark", json=mark, headers=WHO).json()["mark"]
    assert row == mark_row(
        dataset="orders", period="2025-04", mark="accepted", reason="ok", author="bo@example.com", created_at=NOW
    )
    assert client.post("/api/stability/mark", json=mark, headers=WHO).json()["duplicate"] is True
    assert len(sql.rows("main.mon.stability_marks")) == 1
    refused = client.post("/api/stability/mark", json={**mark, "mark": "excluded"}, headers=OTHER)
    assert refused.status_code == 409 and refused.json()["newer"]["mark_id"] == row["mark_id"]
    undo = {"name": "orders", "period": "2025-04", "reason": "wrong", "seen": row["mark_id"]}
    assert client.post("/api/stability/unmark", json=undo, headers=OTHER).is_success
    assert [r["mark"] for r in sql.rows("main.mon.stability_marks")] == ["accepted", "unmarked"]


def test_the_alert_queue_shows_a_decision_at_once_as_pending_until_a_run_folds_it() -> None:
    client, sql, _ = _client()
    sql.tables["main.mon.stability_open_alerts"] = [
        {"dataset": "orders", "alert_id": "a1", "severity": "high", "effective_state": "open", "action": None},
    ]
    sql.tables["main.mon.stability_runs"] = [{"dataset": "orders", "finished_at": "2026-01-15T00:00:00Z"}]
    queue = client.get("/api/stability/alerts?name=orders").json()["alerts"]
    assert queue[0]["pending"] is False and queue[0]["seen"] == ""
    ignore = {"name": "orders", "alert_id": "a1", "action": "ignore", "reason": "known", "days": "7", "seen": ""}
    row = client.post("/api/stability/action", json=ignore, headers=WHO).json()["action"]
    shown = client.get("/api/stability/alerts?name=orders").json()["alerts"][0]
    assert shown["pending"] is True and shown["effective_state"] == "accepted" and shown["seen"] == row["action_id"]
    assert shown["valid_until"] == "2026-02-08"
    sql.tables["main.mon.stability_runs"].append({"dataset": "orders", "finished_at": "2026-02-01T01:00:00Z"})
    assert client.get("/api/stability/alerts").json()["alerts"][0]["pending"] is False  # the run folded it


def test_the_model_rerun_starts_the_job_and_the_replay_previews_the_stored_rows() -> None:
    client, _, jobs = _client(job_id="42")
    assert client.post("/api/model/rerun", json={}, headers=WHO).json() == {"rerun": {"job_id": 42, "run_id": 9}}
    assert jobs.calls == [{"job_id": 42}]
    unset, _, _ = _client()
    assert "no job" in unset.post("/api/model/rerun", json={}, headers=WHO).json()["error"]
    assert client.get("/api/model/replay?name=churn&as_of=2026-02-01").json() == {
        "replay": [], "cut": None, "decisions_cut": None,
    }  # fmt: skip
    assert "model is required" in client.get("/api/model/replay").json()["error"]
    assert client.get("/api/stability/replay?name=orders").status_code == 404
