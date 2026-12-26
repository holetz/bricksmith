"""Two apps over one store: a decision that two people take at once is never doubled without a word.

Each app is what one process serves: its own operations, its own turns and its own cache. The statements are the real
ones, run by SQLite over one file, so what one app wrote is what the other reads.
"""
# ruff: noqa: S608 - the statements name the tables of the test

from __future__ import annotations

import contextlib
import sqlite3
import threading
from typing import TYPE_CHECKING, Any

import pytest
from starlette.testclient import TestClient

from bricksmith.app.cache import ReadCache
from bricksmith.app.server import create_app
from bricksmith.monitor.actions import latest_actions
from bricksmith.monitor.errors import MonitorError
from bricksmith.monitor.model.ops import ModelOperations
from bricksmith.monitor.model.tables import SCHEMAS as MODEL_SCHEMAS
from bricksmith.monitor.operations import SERIES_LIMIT
from bricksmith.monitor.stability.ops import Operations
from bricksmith.monitor.stability.tables import SCHEMAS

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

HOST = "localhost:8765"
NOON = "2026-02-01T12:00:00+00:00"
SECRET = "hunter2-token"  # noqa: S105 - invented, to look for in what the app answers
ANA, BO = "ana@garden.example", "bo@garden.example"


class Store:
    """The table of decisions in one file. ``before_insert`` runs once, between the check of a write and its row."""

    def __init__(self, path: Path) -> None:
        self.path = str(path / "store.db")
        self.before_insert: Callable[[], Any] | None = None
        self.refuse: Callable[[str], bool] = lambda _statement: False
        self.statements: list[str] = []
        for prefix, schema in (("stability", SCHEMAS), ("model_monitoring", MODEL_SCHEMAS)):
            self.run(f"CREATE TABLE main.mon.{prefix}_actions ({', '.join(f'`{c}`' for c in schema['actions'])})")
        self.statements.clear()

    def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401
        self.statements.append(statement)
        if self.refuse(statement):
            msg = f"[FAILED] cannot reach https://ana:{SECRET}@garden.example"
            raise MonitorError(msg)
        if statement.startswith("INSERT") and self.before_insert is not None:
            hook, self.before_insert = self.before_insert, None
            hook()
        text = statement.replace("main.mon.", "").replace("CAST(:valid_until AS DATE)", ":valid_until")
        with contextlib.closing(sqlite3.connect(self.path, timeout=20, isolation_level=None)) as file:
            file.row_factory = sqlite3.Row
            return [dict(r) for r in file.execute(text, dict(params or {})).fetchall()]

    def rows(self, table: str = "stability_actions") -> list[dict[str, Any]]:
        return self.run(f"SELECT * FROM main.mon.{table}")


@pytest.fixture
def shared(tmp_path: Path) -> Store:
    return Store(tmp_path)


def process(shared: Store, now: str = NOON, *, sql: Any = None) -> TestClient:  # noqa: ANN401
    """Return a client of one more app over ``shared``, whose clock says ``now``."""
    runner = sql or shared
    ops = {
        "stability": Operations(runner, "main.mon", now=lambda: now),
        "model": ModelOperations(runner, "main.mon", now=lambda: now),
    }
    app = create_app(lambda _t: ops, allowed_hosts=(HOST,), clock=lambda: now, cache=ReadCache())  # pyright: ignore[reportArgumentType]
    return TestClient(app, base_url=f"http://{HOST}")


def decide(client: TestClient, who: str, action: str, *alerts: str, seen: str = "", kind: str = "stability") -> Any:  # noqa: ANN401
    targets = [{"name": a.split("-")[0], "alert_id": a, "seen": seen} for a in alerts or ("beds-1",)]
    body = {"decision": {"action": action, "reason": f"by {who}"}, "targets": targets}
    return client.post(f"/api/{kind}/actions", json=body, headers={"x-forwarded-email": who})


@pytest.mark.parametrize(
    ("theirs", "yours"),
    [
        ("2026-02-01T11:59:59+00:00", True),  # the clock of the other process is behind: their row is not the latest
        ("2026-02-01T12:00:01+00:00", False),
    ],
)
@pytest.mark.parametrize("kind", ["stability", "model"])
def test_the_one_who_wrote_later_is_told_who_else_decided_and_what_counts(
    shared: Store, theirs: str, kind: str, *, yours: bool
) -> None:
    other = process(shared, theirs)
    shared.before_insert = lambda: decide(other, BO, "analysis", kind=kind)
    said = "ignore" if kind == "stability" else "analysis"
    body = {"decision": {"action": said, "reason": "known", **({"days": "7"} if said == "ignore" else {})}}
    reply = process(shared).post(
        f"/api/{kind}/actions", headers={"x-forwarded-email": ANA},
        json={**body, "targets": [{"name": "beds", "alert_id": "beds-1", "seen": ""}]},
    )  # fmt: skip
    assert reply.status_code == 200
    (told,) = reply.json()["others"]
    assert (told["name"], told["alert_id"], told["yours"]) == ("beds", "beds-1", yours)
    assert [(d["author"], d["action"]) for d in told["decisions"]] == [(BO, "analysis")]
    assert told["counts"]["author"] == (ANA if yours else BO)
    table = "stability_actions" if kind == "stability" else "model_monitoring_actions"
    assert {r["author"] for r in shared.rows(table)} == {ANA, BO}  # both signed rows stay


@pytest.mark.parametrize("who", ["ana", "bo", "cy", "di", "eve"])
def test_a_tie_in_the_same_second_names_the_winner_the_fold_takes(shared: Store, who: str) -> None:
    other = process(shared)
    shared.before_insert = lambda: decide(other, f"{who}-2@garden.example", "analysis")
    (told,) = decide(process(shared), ANA, "analysis").json()["others"]
    folded = latest_actions(shared.rows(), "beds", "dataset")["beds-1"]
    assert told["counts"]["action_id"] == folded["action_id"]
    assert told["yours"] == (folded["author"] == ANA)
    (queued,) = Operations(shared, "main.mon").latest_decisions("beds")  # the SQL of the queue takes the same one
    assert queued["action_id"] == folded["action_id"]


def test_a_row_of_the_second_the_check_saw_is_told_too(shared: Store) -> None:
    """``created_at`` has seconds only: a rival of the same second as the decision that was seen can sort before it."""
    for number, (first, second) in enumerate((a, b) for a in "xyz" for b in "xyz" if a != b):
        alert = f"beds-{number}"
        seen = decide(process(shared), first, "analysis", alert).json()["actions"][0]["action_id"]
        shared.before_insert = lambda who=second, a=alert, s=seen: decide(process(shared), who, "analysis", a, seen=s)
        reply = decide(process(shared, "2026-02-01T12:00:05+00:00"), ANA, "analysis", alert, seen=seen)
        (told,) = reply.json()["others"]
        assert ([d["author"] for d in told["decisions"]], told["yours"]) == ([second], True)


@pytest.mark.parametrize("kind", ["stability", "model"])
def test_an_old_decision_of_the_second_that_lost_is_no_news_and_a_new_rival_is_told_alone(
    shared: Store, kind: str
) -> None:
    alerts = ("beds-1", "beds-2")
    shared.before_insert = lambda: decide(process(shared), BO, "analysis", *alerts, kind=kind)
    decide(process(shared), ANA, "analysis", *alerts, kind=kind)  # both pass the check in one second
    table = "stability_actions" if kind == "stability" else "model_monitoring_actions"
    held = latest_actions(shared.rows(table), "beds", "dataset" if kind == "stability" else "model")
    later = "2026-05-01T12:00:00+00:00"
    seen = held["beds-1"]["action_id"]
    reply = decide(process(shared, later), "cy@garden.example", "analysis", "beds-1", seen=seen, kind=kind).json()
    assert reply["actions"]
    assert "others" not in reply

    rival, seen2 = process(shared, "2026-05-01T12:00:01+00:00"), held["beds-2"]["action_id"]
    shared.before_insert = lambda: decide(rival, "di@garden.example", "analysis", "beds-2", seen=seen2, kind=kind)
    reply = decide(process(shared, later), "eve@garden.example", "analysis", "beds-2", seen=seen2, kind=kind).json()
    (told,) = reply["others"]
    assert [d["author"] for d in told["decisions"]] == ["di@garden.example"]


@pytest.mark.parametrize("alerts", [("beds-1",), ("beds-1", "beds-2")], ids=["one", "many"])
def test_a_history_that_cannot_be_read_before_the_write_refuses_nothing(shared: Store, alerts: tuple[str, ...]) -> None:
    shared.before_insert = lambda: decide(process(shared), BO, "analysis", *alerts)
    decide(process(shared), ANA, "analysis", *alerts)  # two decisions of one second: one of them lost
    held = latest_actions(shared.rows(), "beds", "dataset")
    before, failed = len(shared.rows()), []

    def once(statement: str) -> bool:
        """Refuse the first read of the history: the one before the write."""
        refused = f"LIMIT {SERIES_LIMIT + 1}" in statement and not failed
        failed.extend([statement] if refused else [])
        return refused

    rival, last = process(shared, "2026-05-01T12:00:01+00:00"), alerts[-1]
    shared.before_insert = lambda: decide(rival, "di@garden.example", "analysis", last, seen=held[last]["action_id"])
    shared.refuse = once
    targets = [{"name": "beds", "alert_id": a, "seen": held[a]["action_id"]} for a in alerts]
    said, many = {"action": "analysis", "reason": "again"}, len(alerts) > 1
    reply = process(shared, "2026-05-01T12:00:00+00:00").post(
        "/api/stability/actions" if many else "/api/stability/action",
        headers={"x-forwarded-email": "eve@garden.example"},
        json={"decision": said, "targets": targets} if many else {**said, **targets[0]},
    )  # fmt: skip
    assert reply.status_code == 200
    written = reply.json()["actions"] if many else [reply.json()["action"]]
    assert [r["alert_id"] for r in written] == list(alerts)
    assert len(failed) == 1  # one read per dataset, however many alerts
    assert len(shared.rows()) == before + len(alerts) + 1  # mine and the rival's
    (told,) = reply.json()["others"]  # the old loser of the second is left out, the rival is not
    assert (told["alert_id"], [d["author"] for d in told["decisions"]]) == (last, ["di@garden.example"])
    assert reply.json()["others_unread"] == "the statement failed"
    assert SECRET not in reply.text


def test_of_two_real_threads_in_two_apps_at_least_one_is_told_every_time(shared: Store) -> None:
    for number in range(8):
        gate = threading.Barrier(2)  # neither app appends before both have passed their check
        alert, replies = f"beds-{number}", {}

        class Slow:
            """The store, whose rows wait until both checks are done."""

            def run(self, statement: str, params: Any = None, gate: threading.Barrier = gate) -> list[dict[str, Any]]:  # noqa: ANN401
                if statement.startswith("INSERT"):
                    gate.wait(20)
                return shared.run(statement, params)

        def go(who: str, app: TestClient, alert: str = alert, replies: dict[str, Any] = replies) -> None:
            replies[who] = decide(app, who, "analysis", alert)

        threads = [threading.Thread(target=go, args=(who, process(shared, sql=Slow()))) for who in (ANA, BO)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        assert [r.status_code for r in replies.values()] == [200, 200]
        told = {who: r.json()["others"][0] for who, r in replies.items() if "others" in r.json()}
        assert told
        winner = latest_actions(shared.rows(), "beds", "dataset")[alert]
        for who, said in told.items():
            assert [d["author"] for d in said["decisions"]] == [BO if who == ANA else ANA]
            assert (said["counts"]["action_id"], said["yours"]) == (winner["action_id"], winner["author"] == who)


def test_a_write_nobody_met_reads_once_per_dataset_and_tells_nothing(shared: Store) -> None:
    client = process(shared)
    reply = decide(client, ANA, "analysis", "beds-1", "beds-2", "pots-1").json()
    assert not {"others", "others_unread"} & set(reply)
    assert [s.split()[0] for s in shared.statements] == ["SELECT"] * 2 + ["INSERT"] * 3 + ["SELECT"] * 2
    shared.statements.clear()
    seen = reply["actions"][0]["action_id"]
    later = decide(process(shared, "2026-02-02T12:00:00+00:00"), BO, "analysis", seen=seen).json()
    assert "others" not in later  # the decision the person saw is no news
    shared.statements.clear()
    again = decide(process(shared, "2026-02-02T12:00:00+00:00"), BO, "analysis", seen=seen)
    assert again.json()["duplicates"] == 1
    assert len(shared.statements) == 1  # nothing was written, so nothing is read again


def test_a_second_look_that_fails_keeps_the_rows_and_says_so_with_no_secret(shared: Store) -> None:
    shared.refuse = lambda statement: "LIMIT" in statement
    reply = process(shared).post(
        "/api/stability/action", headers={"x-forwarded-email": ANA},
        json={"name": "beds", "alert_id": "beds-1", "seen": "", "action": "analysis", "reason": "looking"},
    )  # fmt: skip
    assert reply.status_code == 200
    assert reply.json()["others_unread"] == "the statement failed"
    assert reply.json()["action"]["author"] == ANA
    assert SECRET not in reply.text
    assert len(shared.rows()) == 1


def test_a_write_that_stops_midway_still_tells_of_the_other_person(shared: Store) -> None:
    other = process(shared, "2026-02-01T12:00:01+00:00")
    shared.before_insert = lambda: decide(other, BO, "analysis")
    inserts: list[str] = []

    class Failing:
        """The store, which refuses the second row of this app."""

        def run(self, statement: str, params: Any = None) -> list[dict[str, Any]]:  # noqa: ANN401
            if statement.startswith("INSERT"):
                inserts.append(statement)
                if len(inserts) == 2:
                    raise MonitorError(SECRET)
            return shared.run(statement, params)

    reply = decide(process(shared, sql=Failing()), ANA, "analysis", "beds-1", "beds-2")
    assert reply.status_code == 502
    assert "1 of 2 decisions were written" in reply.json()["error"]
    assert [(o["alert_id"], o["counts"]["author"]) for o in reply.json()["others"]] == [("beds-1", BO)]
    assert SECRET not in reply.text
