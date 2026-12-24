"""The queue of every entity, the figures of the overview, and two people who decide on one alert at once."""
# ruff: noqa: ARG002, PT018 - fakes that keep the signatures they stand for, and dense assertions

from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING, Any

import pytest
from starlette.testclient import TestClient

from bricksmith.app.cache import ReadCache
from bricksmith.app.server import create_app
from bricksmith.monitor.actions import RESOLUTIONS, action_row
from bricksmith.monitor.errors import MonitorError
from bricksmith.monitor.model.ops import ModelOperations
from bricksmith.monitor.operations import Response
from bricksmith.monitor.stability.ops import Behind, Operations

if TYPE_CHECKING:
    from collections.abc import Callable

HOST = "localhost:8765"
NOW = "2026-02-01T00:00:00+00:00"
WHO = {"x-forwarded-email": "bo@example.com"}
OTHER = {"x-forwarded-email": "cy@example.com"}
SECRET = "hunter2-token"  # noqa: S105 - invented, to look for in what the app answers
IGNORE = {"action": "ignore", "reason": "known", "days": "7"}


class Tables:
    """Stability operations over lists, slow enough between the check and the write for two calls to meet."""

    def __init__(self, delay: float = 0.0) -> None:
        self.rows: list[dict[str, Any]] = []
        self.fail: Exception | None = None
        self.calls: list[str] = []
        self.delay, self.fail_after = delay, 99

    def _said(self, read: str) -> None:
        self.calls.append(read)
        if self.fail:
            raise self.fail

    def status(self) -> list[dict[str, Any]]:
        return []

    def alerts(self, name: str | None = None) -> list[dict[str, Any]]:
        self._said("alerts")
        every = [{"dataset": d, "alert_id": f"{d}-1", "severity": "critical", "state": "open"} for d in ("a", "b")]
        return [r for r in every if name in (None, r["dataset"])]

    def latest_decisions(self, name: str | None = None) -> list[dict[str, Any]]:
        self._said("decisions")
        found = [dict(r) for r in self.rows if name in (None, r["dataset"])]
        time.sleep(self.delay)
        return found

    def latest_finished(self, name: str | None = None) -> list[dict[str, Any]]:
        self._said("runs")
        return []

    def response(self) -> Response:
        self._said("response")
        return Response(7, 3, 1)

    def behind(self) -> Behind:
        self._said("behind")
        return Behind(2, ({"name": "a", "periods": 2},), 1, 3, 0)

    def decide(self, name: str, /, **fields: str) -> dict[str, Any]:
        if len(self.rows) >= self.fail_after:
            msg = f"[FAILED] INSERT refused at https://user:{SECRET}@host"
            raise MonitorError(msg)
        row = action_row(entity="dataset", name=name, created_at=NOW, resolutions=RESOLUTIONS, **fields)  # pyright: ignore[reportArgumentType]
        self.rows.append(row)
        return row


def _client(ops: object, *, kind: str = "stability", **options: Any) -> TestClient:  # noqa: ANN401
    app = create_app(lambda _t: {kind: ops}, allowed_hosts=(HOST,), clock=lambda: NOW, **options)  # pyright: ignore[reportArgumentType]
    return TestClient(app, base_url=f"http://{HOST}")


def _together(*calls: Callable[[], Any]) -> list[Any]:
    found: list[Any] = [None] * len(calls)
    start = threading.Barrier(len(calls))

    def run(at: int) -> None:
        start.wait()
        found[at] = calls[at]()

    threads = [threading.Thread(target=run, args=(at,)) for at in range(len(calls))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    return found


def _decision(*names: str) -> dict[str, Any]:
    return {"decision": IGNORE, "targets": [{"name": n, "alert_id": f"{n}-1", "seen": ""} for n in names]}


def test_the_figures_are_one_read_each_with_what_the_page_says() -> None:
    ops = Tables()
    client = _client(ops)
    found = client.get("/api/stability/response").json()["response"]
    assert (found["alerts"], found["days"], found["undated"], found["minimum"]) == (7, 3, 1, 5)
    assert client.get("/api/stability/behind").json()["behind"]["late"] == [{"name": "a", "periods": 2}]
    assert ops.calls == ["response", "behind"]


def test_the_model_monitor_has_no_periods_behind() -> None:
    class Sql:
        def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401
            return [{"alerts": "0", "days": None, "undated": "0"}]

    client = _client(ModelOperations(Sql(), "main.mon"), kind="model")
    assert client.get("/api/model/behind").status_code == 404
    assert client.get("/api/model/response").json()["response"]["days"] is None


@pytest.mark.parametrize("read", ["response", "behind", "alerts"])
@pytest.mark.parametrize("cached", [True, False])
@pytest.mark.parametrize(
    ("error", "said"),
    [
        (MonitorError(f"statement failed: near '{SECRET}'"), "the statement failed"),
        (MonitorError(f"[TABLE_OR_VIEW_NOT_FOUND] `{SECRET}`.`x`"), "a table it reads was not found"),
        (RuntimeError(f"[portal.monitoring] scope must be catalog.schema, not '{SECRET}'"), "the statement failed"),
        (OSError(f"https://user:{SECRET}@host timed out"), "the workspace did not answer in time"),
    ],
)
def test_a_failed_read_says_why_and_never_repeats_the_error(  # noqa: PLR0913 - one per case of the table
    read: str,
    *,
    cached: bool,
    error: Exception,
    said: str,
    capfd: pytest.CaptureFixture[str],
    caplog: Any,  # noqa: ANN401
) -> None:
    ops = Tables()
    ops.fail = error
    reply = _client(ops, cache=ReadCache() if cached else None).get(f"/api/stability/{read}")
    assert reply.status_code == 502 and said in reply.json()["error"]
    written = capfd.readouterr()
    assert SECRET not in reply.text + written.out + written.err + caplog.text


def test_a_failure_to_reach_the_operations_says_nothing_of_the_setting(capfd: pytest.CaptureFixture[str]) -> None:
    def refuse(_token: str | None) -> Any:  # noqa: ANN401
        msg = f"[portal.monitoring] scope must be catalog.schema, not '{SECRET}'"
        raise RuntimeError(msg)

    app = create_app(refuse, allowed_hosts=(HOST,), cache=ReadCache())
    client = TestClient(app, base_url=f"http://{HOST}")
    for read in ("response", "behind", "alerts"):
        assert SECRET not in client.get(f"/api/stability/{read}").text
    assert SECRET not in capfd.readouterr().err


def test_a_decision_renews_the_response_time_and_the_queue_of_every_dataset() -> None:
    ops = Tables()
    client = _client(ops, cache=ReadCache())
    for _ in range(2):
        for read in ("response", "behind", "alerts"):
            client.get(f"/api/stability/{read}")
    assert ops.calls == ["response", "behind", "runs", "alerts", "decisions"]
    assert client.post("/api/stability/actions", json=_decision("a", "b"), headers=WHO).is_success
    ops.calls.clear()
    assert [r["pending"] for r in client.get("/api/stability/alerts").json()["alerts"]] == [True, True]
    for read in ("response", "behind"):
        client.get(f"/api/stability/{read}")
    assert ops.calls == ["runs", "alerts", "decisions", "response"]


def test_a_decision_on_two_datasets_is_one_signed_row_per_alert() -> None:
    ops = Tables()
    assert _client(ops).post("/api/stability/actions", json=_decision("a", "b"), headers=WHO).is_success
    assert [(r["dataset"], r["alert_id"], r["author"]) for r in ops.rows] == [
        ("a", "a-1", "bo@example.com"),
        ("b", "b-1", "bo@example.com"),
    ]


def test_of_two_people_who_decide_at_once_the_second_is_told() -> None:
    ops = Tables(delay=0.05)
    client = _client(ops)
    one = {"name": "a", "alert_id": "a-1", "seen": "", **IGNORE}
    replies = _together(
        lambda: client.post("/api/stability/action", json=one, headers=WHO),
        lambda: client.post("/api/stability/actions", json=_decision("b", "a"), headers=OTHER),
    )
    assert sorted(r.status_code for r in replies) == [200, 409]
    assert len([r for r in ops.rows if r["dataset"] == "a"]) == 1
    refused = next(r for r in replies if r.status_code == 409).json()
    assert refused["newer"]["alert_id"] == "a-1"


def test_two_bulk_decisions_in_opposite_orders_do_not_wait_for_each_other_for_ever() -> None:
    ops = Tables(delay=0.02)
    client = _client(ops)
    replies = _together(
        *(
            lambda names=names, who=who: client.post("/api/stability/actions", json=_decision(*names), headers=who)
            for names, who in ((("a", "b"), WHO), (("b", "a"), OTHER))
        )
    )
    assert sorted(r.status_code for r in replies) == [200, 409] and len(ops.rows) == 2


def test_a_bulk_decision_that_stops_midway_says_how_many_rows_it_wrote() -> None:
    ops = Tables()
    ops.fail_after = 1
    client = _client(ops, cache=ReadCache())
    client.get("/api/stability/alerts")
    reply = client.post("/api/stability/actions", json=_decision("a", "b"), headers=WHO)
    assert reply.status_code == 502 and "1 of 2 decisions were written" in reply.json()["error"]
    assert SECRET not in reply.text
    assert [r["pending"] for r in client.get("/api/stability/alerts").json()["alerts"]] == [True, False]


def test_the_queue_of_every_dataset_is_three_statements_and_the_decisions_say_their_cut() -> None:
    class Sql:
        statements = 0

        def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401
            self.statements += 1
            return []

    sql = Sql()
    client = _client(Operations(sql, "main.mon"))
    assert client.get("/api/stability/alerts").json() == {"alerts": []}
    assert sql.statements == 3
    assert client.get("/api/stability/actions").json() == {"actions": [], "cut": None}
    assert sql.statements == 4
