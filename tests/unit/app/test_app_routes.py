"""The app's routes: the overview and reads of both monitors, the verbs' rows on write, refusals and on-behalf-of."""
# ruff: noqa: PT018 - dense assertions

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from starlette.testclient import TestClient

from bricksmith.app.access import Access
from bricksmith.app.server import create_app
from bricksmith.monitor.errors import MonitorError
from bricksmith.monitor.model.ops import ModelOperations
from bricksmith.monitor.stability.ops import Operations

if TYPE_CHECKING:
    from collections.abc import Mapping

    import pytest

HOST = "localhost:8765"
JSON = {"content-type": "application/json"}
NOW = "2026-02-01T00:00:00+00:00"


class _Sql:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401
        self.calls.append((statement, dict(params or {})))
        if not statement.startswith("SELECT"):
            return []
        return [{"model": "churn", "light": "red"}] if "model_monitoring_" in statement else [{"dataset": "orders"}]


class _Jobs:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def run_now(self, **kwargs: Any) -> SimpleNamespace:  # noqa: ANN401
        self.calls.append(kwargs)
        return SimpleNamespace(run_id=5)


def _client(
    *,
    monitors: tuple[str, ...] = ("stability", "model"),
    **kwargs: Any,  # noqa: ANN401
) -> tuple[TestClient, _Sql, _Jobs, list]:
    sql, jobs, tokens = _Sql(), _Jobs(), []

    def ops_for(token: str | None) -> Mapping[str, Any]:
        tokens.append(token)
        built = {
            "stability": Operations(sql, "main.mon", jobs=jobs, now=lambda: NOW),
            "model": ModelOperations(sql, "main.mon", now=lambda: NOW),
        }
        return {k: v for k, v in built.items() if k in monitors}

    app = create_app(ops_for, allowed_hosts=(HOST,), clock=lambda: NOW, **kwargs)
    return TestClient(app, base_url=f"http://{HOST}"), sql, jobs, tokens


def test_the_series_read_carries_what_its_limit_left_out(monkeypatch: pytest.MonkeyPatch) -> None:
    client, sql, _, _ = _client()
    for kind, name, period in (("stability", "orders", "period"), ("model", "churn", "monitoring_period")):
        rows = [{period: "2026-01"}, *({period: "2025-12"} for _ in range(5000))]
        monkeypatch.setattr(sql, "run", lambda *_a, found=rows: found)
        assert client.get(f"/api/{kind}/series?name={name}").json() == {
            "series": [{period: "2026-01"}], "cut": {"since": "2026-01", "partial": False},
        }  # fmt: skip
        monkeypatch.setattr(sql, "run", lambda *_a, found=rows[:2]: found)
        assert client.get(f"/api/{kind}/series?name={name}").json()["cut"] is None


def test_the_marks_read_carries_what_its_limit_left_out(monkeypatch: pytest.MonkeyPatch) -> None:
    client, sql, _, _ = _client()
    new = {"period": "2026-01", "mark": "excluded", "created_at": "2026-01-31"}
    rows = [new, *({"period": f"p{n}", "mark": "excluded", "created_at": "2025-12-01"} for n in range(5000))]
    monkeypatch.setattr(sql, "run", lambda *_a: rows)
    assert client.get("/api/stability/marks").json() == {
        "marks": [new], "cut": {"since": "2026-01-31", "partial": False},
    }  # fmt: skip
    monkeypatch.setattr(sql, "run", lambda *_a: rows[:1])
    assert client.get("/api/stability/marks").json() == {"marks": [new], "cut": None}


def test_operations_with_only_the_list_of_marks_say_nothing_of_a_cut(monkeypatch: pytest.MonkeyPatch) -> None:
    client, _, _, _ = _client()
    monkeypatch.setattr(Operations, "read_marks", None)
    monkeypatch.setattr(Operations, "marks", lambda *_a: [{"period": "2026-01"}])
    assert client.get("/api/stability/marks?name=orders").json() == {"marks": [{"period": "2026-01"}]}


def test_the_overview_and_the_reads_of_both_monitors() -> None:
    client, sql, _, _ = _client()
    overview = client.get("/api/overview").json()["monitors"]
    assert overview["stability"] == [{"dataset": "orders"}] and overview["model"] == [
        {"model": "churn", "light": "red"}
    ]
    assert client.get("/api/model/status").json()["status"][0]["model"] == "churn"
    assert client.get("/api/stability/series?name=orders&metric=psi").status_code == 200
    assert sql.calls[-1][1] == {"dataset": "orders", "metric": "psi"}
    assert client.get("/api/model/series?name=churn&column=score").status_code == 200
    assert sql.calls[-1][1] == {"model": "churn", "column": "score"}
    for name in ("alerts", "actions", "runs"):
        assert client.get(f"/api/model/{name}?name=churn").status_code == 200
        assert sql.calls[-1][1] == {"model": "churn"}
        assert client.get(f"/api/stability/{name}").status_code == 200
        assert sql.calls[-1][1] == {}
    assert client.get("/api/stability/runs?name=orders&limit=3").status_code == 200
    assert sql.calls[-1][0].endswith("LIMIT 3")
    assert client.get("/api/stability/marks?name=orders").status_code == 200
    assert "stability_marks" in sql.calls[-1][0]


def test_unknown_routes_monitors_and_reads_are_404_and_bad_queries_400() -> None:
    client, _, _, _ = _client(monitors=("stability",))
    assert client.get("/api/model/status").status_code == 404  # not configured
    assert client.get("/api/billing/status").json() == {"error": "monitor not configured: billing"}
    assert client.get("/api/stability/nope").status_code == 404
    assert client.get("/elsewhere").status_code == 404
    assert client.get("/api/stability/runs?limit=x").status_code == 400
    assert "dataset is required" in client.get("/api/stability/series").json()["error"]
    only_model, _, _, _ = _client(monitors=("model",))
    assert only_model.get("/api/model/marks").status_code == 404
    assert only_model.post("/api/stability/mark", json={}).status_code == 404


def test_writes_append_the_verbs_rows_for_both_monitors() -> None:
    client, sql, jobs, _ = _client(job_id="42", access=Access(local_author="ana"))
    mark = {"name": "orders", "period": "2025-04", "mark": "excluded", "reason": "migration", "author": "ana"}
    reply = client.post("/api/stability/mark", json=mark).json()
    assert reply["mark"]["mark"] == "excluded" and reply["mark"]["created_at"] == NOW
    assert sql.calls[-1][0].startswith("INSERT INTO main.mon.stability_marks")
    undo = {k: v for k, v in mark.items() if k != "mark"}
    assert client.post("/api/stability/unmark", json=undo).status_code == 200
    assert sql.calls[-1][1]["mark"] == "unmarked"
    act = {"name": "orders", "alert_id": "a1", "action": "closed", "resolution": "false_positive", "reason": "ok"}
    assert client.post("/api/stability/action", json={**act, "author": "ana"}).status_code == 200
    assert sql.calls[-2][0].startswith("INSERT INTO main.mon.stability_actions")  # then the decisions are read again
    model = {"name": "churn", "alert_id": "m1", "action": "risk_accepted", "reason": "known", "author": "ana"}
    row = client.post("/api/model/action", json={**model, "valid_until": "2026-02-08"}).json()["action"]
    assert row["model"] == "churn" and row["valid_until"] == "2026-02-08"
    assert sql.calls[-2][0].startswith("INSERT INTO main.mon.model_monitoring_actions")
    assert client.post("/api/stability/reprocess", json={"periods": "2026-01..2026-02"}).status_code == 200
    assert jobs.calls == [{"job_id": 42, "job_parameters": {"reprocess": "2026-01..2026-02"}}]


def test_the_author_defaults_to_the_forwarded_user_and_refusals_are_400() -> None:
    client, sql, _, _ = _client()
    mark = {"name": "orders", "period": "2025-04", "mark": "accepted", "reason": "ok"}
    assert client.post("/api/stability/mark", json=mark, headers={"x-forwarded-email": "bo@example.com"}).is_success
    assert sql.calls[-1][1]["author"] == "bo@example.com"
    writes = len(sql.calls)
    refused = client.post("/api/stability/mark", json=mark)  # no author at all
    assert refused.status_code == 400 and "author" in refused.json()["error"]
    assert client.post("/api/stability/reprocess", json={"periods": "2026-01"}).status_code == 400  # no job
    assert "missing: period" in client.post("/api/stability/mark", json={"name": "o", "mark": "x"}).json()["error"]
    who = {"x-forwarded-email": "a@example.com"}
    model = {"name": "churn", "alert_id": "m1", "action": "closed", "reason": "r", "resolution": "x"}
    assert client.post("/api/model/action", json=model, headers=who).json() == {
        "error": "model: resolution not accepted"
    }
    bad_action = {"name": "churn", "alert_id": "m1", "action": "deleted", "reason": "r"}
    assert (
        client.post("/api/model/action", json=bad_action, headers=who).status_code == 400
    )  # the verb's own validation
    assert client.post("/api/stability/mark", content=b"[1]", headers=JSON).status_code == 400
    assert client.post("/api/stability/mark", content=b"{", headers=JSON).status_code == 400
    assert len(sql.calls) == writes


def test_an_unexpected_failure_shows_nothing_and_on_behalf_of_needs_the_user_token() -> None:
    def boom(_token: str | None) -> Mapping[str, Any]:
        msg = "secret detail"
        raise RuntimeError(msg)

    broken = TestClient(create_app(boom, allowed_hosts=(HOST,)), base_url=f"http://{HOST}")
    reply = broken.get("/api/overview")
    assert reply.status_code == 500 and "secret" not in reply.text
    client, _, _, tokens = _client(on_behalf_of=True)
    assert client.get("/api/overview").status_code == 401 and tokens == []
    assert client.get("/api/overview", headers={"x-forwarded-access-token": "tok"}).status_code == 200
    assert tokens == ["tok"]
    local, _, _, local_tokens = _client()
    local.get("/api/overview", headers={"x-forwarded-access-token": "ignored"})
    assert local_tokens == [None]  # a token is used only when the app runs on behalf of the user


def test_the_guards_wrap_every_route() -> None:
    client, sql, _, _ = _client()
    assert client.get("/api/overview", headers={"host": "evil.example"}).status_code == 403
    form = {"content-type": "application/x-www-form-urlencoded"}
    assert client.post("/api/stability/mark", content=b"name=o", headers=form).status_code == 415
    assert sql.calls == []
    assert client.get("/api/overview").headers["cache-control"] == "no-store"
    assert len(sql.calls) == 2  # one status read per monitor


WHO = {"x-forwarded-email": "bo@example.com"}
TOKEN = {"x-forwarded-access-token": "tok"}


def test_a_form_that_names_another_author_never_signs_the_row() -> None:
    client, sql, _, _ = _client(access=Access(local_author="local"))
    mark = {"name": "orders", "period": "2025-04", "mark": "accepted", "reason": "ok", "author": "boss@example.com"}
    assert client.post("/api/stability/mark", json=mark, headers=WHO).is_success
    assert sql.calls[-1][1]["author"] == "bo@example.com"
    assert client.post("/api/stability/mark", json=mark).is_success  # no proxy: the fixed local author
    assert sql.calls[-1][1]["author"] == "local"
    act = {"name": "churn", "alert_id": "m1", "action": "analysis", "reason": "r", "author": "boss@example.com"}
    assert client.post("/api/model/action", json=act, headers=WHO).is_success
    assert sql.calls[-2][1]["author"] == "bo@example.com"


def test_on_behalf_of_a_write_needs_the_forwarded_identity() -> None:
    client, sql, _, _ = _client(on_behalf_of=True)
    mark = {"name": "orders", "period": "2025-04", "mark": "accepted", "reason": "ok", "author": "boss@example.com"}
    assert client.post("/api/stability/mark", json=mark, headers=TOKEN).status_code == 401
    assert sql.calls == []
    assert client.post("/api/stability/mark", json=mark, headers={**TOKEN, **WHO}).is_success
    assert sql.calls[-1][1]["author"] == "bo@example.com"


def _roles_client(groups: list[str]) -> tuple[TestClient, _Sql]:
    access = Access({"viewer": ("v",), "operator": ("o",)}, groups_for=lambda _t: groups)
    client, sql, _, _ = _client(on_behalf_of=True, access=access)
    return client, sql


def test_roles_map_groups_to_reads_and_writes_with_a_clear_403(caplog: pytest.LogCaptureFixture) -> None:
    mark = {"name": "orders", "period": "2025-04", "mark": "accepted", "reason": "ok"}
    headers = {**TOKEN, **WHO}
    viewer, sql = _roles_client(["v"])
    assert viewer.get("/api/overview", headers=headers).status_code == 200
    with caplog.at_level(logging.INFO, logger="bricksmith.app.audit"):
        denied = viewer.post("/api/stability/mark", json=mark, headers=headers)
    assert denied.status_code == 403 and "needs operator" in denied.json()["error"]
    assert "user=bo@example.com role=viewer route=POST /api/stability/mark outcome=403" in caplog.text
    assert [c for c in sql.calls if c[0].startswith("INSERT")] == []
    operator, sql = _roles_client(["o"])
    assert operator.post("/api/stability/mark", json=mark, headers=headers).is_success
    assert "author" in sql.calls[-1][1]
    stranger, _ = _roles_client(["other"])
    refused = stranger.get("/api/overview", headers=headers)
    assert refused.status_code == 403 and "no group" in refused.json()["error"]
    assert stranger.get("/api/overview", headers=TOKEN).status_code in (400, 401)  # no identity at all


def test_a_statement_refused_for_missing_privileges_is_403_and_other_failures_stay_400() -> None:
    class Denied:
        def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401, ARG002
            msg = "stability sql: statement failed: [INSUFFICIENT_PERMISSIONS] User does not have SELECT"
            raise MonitorError(msg)

    app = create_app(
        lambda _t: {"stability": Operations(Denied(), "main.mon")}, allowed_hosts=(HOST,), on_behalf_of=False
    )
    reply = TestClient(app, base_url=f"http://{HOST}").get("/api/stability/status")
    assert reply.status_code == 403 and "grants" in reply.json()["error"]


def test_the_alerts_read_never_scans_the_run_history() -> None:
    client, sql, _, _ = _client()
    for path in ("/api/stability/alerts?name=orders", "/api/model/alerts", "/api/stability/alerts"):
        assert client.get(path).status_code == 200
    statements = [statement for statement, _ in sql.calls]
    assert not any("LIMIT 1000" in statement for statement in statements)
    assert sum("MAX(`finished_at`)" in statement and "GROUP BY" in statement for statement in statements) == 3
