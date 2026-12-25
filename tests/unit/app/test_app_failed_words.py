"""The monitoring app and the monitors: a statement the workspace refused is never repeated, a validation text is."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, NoReturn, cast

import pytest
from starlette.testclient import TestClient

from bricksmith.app.lakebase import Accelerator, Store
from bricksmith.app.server import create_app
from bricksmith.errors import PlatformError
from bricksmith.monitor.errors import MonitorError, StatementError
from bricksmith.monitor.lakebase import sync_tables
from bricksmith.monitor.settings import load_settings
from bricksmith.monitor.stability import routine
from bricksmith.monitor.stability.ops import Operations
from bricksmith.monitor.stability.rulestable import load_rules
from bricksmith.monitor.stability.sql import SqlRunner

if TYPE_CHECKING:
    from collections.abc import Callable

HOST = "localhost:8765"
WHO = {"x-forwarded-email": "bo@example.com"}
SECRET = "s3cr3tInvented"  # noqa: S105 - looked for in what is shown and logged
QUOTED = f"cannot reach https://ana:{SECRET}@garden.example/x near '{SECRET}'"
DECISION = {"action": "ignore", "reason": "known", "days": "7"}


def _refusing(message: str) -> SqlRunner:
    """Return the real runner over a warehouse that refuses every statement with ``message``."""
    refused = SimpleNamespace(
        statement_id="s1", status=SimpleNamespace(state="FAILED", error=SimpleNamespace(message=message))
    )
    api = SimpleNamespace(execute_statement=lambda **_: refused)
    return SqlRunner(SimpleNamespace(statement_execution=api), "wh1", parameter=lambda n, v: (n, v))


def _client(sql: object) -> TestClient:
    app = create_app(lambda _t: {"stability": Operations(cast("Any", sql), "main.mon")}, allowed_hosts=(HOST,))
    return TestClient(app, base_url=f"http://{HOST}", headers=WHO)


@pytest.mark.parametrize(
    ("message", "status", "said"),
    [
        (QUOTED, 400, "the statement failed"),
        (f"[INSUFFICIENT_PERMISSIONS] no SELECT: {QUOTED}", 403, "access denied by the workspace grants"),
        (f"[TABLE_OR_VIEW_NOT_FOUND] `{SECRET}`.`x`", 400, "a table it reads was not found"),
    ],
)
def test_a_refused_statement_is_answered_in_fixed_words(
    message: str, status: int, said: str, caplog: pytest.LogCaptureFixture, capfd: pytest.CaptureFixture[str]
) -> None:
    client = _client(_refusing(message))
    replies = [
        client.get(f"/api/stability/{path}") for path in ("status", "runs", "series?name=orders", "marks?name=o")
    ]
    replies.append(client.get("/api/overview"))
    assert {(r.status_code, r.json()["error"]) for r in replies[:4]} == {(status, said)}
    target = {"name": "orders", "alert_id": "a1", "seen": ""}
    many = client.post("/api/stability/actions", json={"decision": DECISION, "targets": [target]})
    assert many.status_code == 400
    assert many.json()["error"] == f"target 1 (a1): {said}"
    written = capfd.readouterr()
    assert SECRET not in "".join(r.text for r in (*replies, many)) + caplog.text + written.out + written.err


def test_a_validation_text_of_the_package_still_says_which_field_is_wrong() -> None:
    reply = _client(_refusing(QUOTED)).post(
        "/api/stability/action",
        json={"name": "orders", "alert_id": "a1", "action": "no such action", "reason": "r"},
    )
    assert reply.status_code == 400
    assert "action" in reply.json()["error"]
    assert reply.json()["error"] != "the statement failed"


def test_an_unexpected_failure_logs_its_types_and_frames_and_no_text(
    caplog: pytest.LogCaptureFixture, capfd: pytest.CaptureFixture[str]
) -> None:
    def run(*_args: object) -> NoReturn:
        try:
            raise OSError(QUOTED)  # noqa: TRY301 - the cause of the error below
        except OSError as error:
            raise RuntimeError(QUOTED) from error

    reply = _client(SimpleNamespace(run=run)).get("/api/stability/status")
    assert (reply.status_code, reply.json()) == (500, {"error": "internal error"})
    written = capfd.readouterr()
    assert "RuntimeError" in caplog.text
    assert "caused by OSError" in caplog.text
    assert "in run" in caplog.text
    assert SECRET not in caplog.text + written.out + written.err


def test_a_platform_error_is_not_repeated() -> None:
    def run(*_args: object) -> NoReturn:
        raise PlatformError(QUOTED)

    reply = _client(SimpleNamespace(run=run)).get("/api/stability/status")
    assert (reply.status_code, reply.json()) == (400, {"error": "the statement failed"})


@pytest.mark.parametrize("load", [load_settings, load_rules])
@pytest.mark.parametrize(
    ("message", "said"),
    [
        (QUOTED, "the statement failed (RuntimeError)"),
        (f"PERMISSION_DENIED {QUOTED}", "the grants do not allow it (RuntimeError)"),
    ],
)
def test_a_table_the_run_cannot_read_is_named_with_fixed_words(
    load: Callable[[Any, str], object], message: str, said: str
) -> None:
    def read(_table: str) -> NoReturn:
        raise RuntimeError(message)

    with pytest.raises(MonitorError) as refused:
        load(SimpleNamespace(read=read), "main.mon.t")
    assert refused.value.message.endswith(f"main.mon.t cannot be read: {said}")


@pytest.mark.parametrize(
    ("error", "said"),
    [
        (StatementError(QUOTED), "the statement failed (StatementError)"),
        (OSError(QUOTED), "the statement failed (OSError)"),
        (MonitorError("the scope must be catalog.schema"), "the scope must be catalog.schema"),
    ],
)
def test_the_routine_says_why_its_tables_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch, error: Exception, said: str
) -> None:
    def refuse(*_args: object) -> NoReturn:
        raise error

    monkeypatch.setattr(routine, "_status_rows", refuse)
    context = SimpleNamespace(options={"warehouse": "wh1", "scope": "main.mon"})
    assert routine.stability(cast("Any", context)).summary == f"the stability tables cannot be read: {said}"


def test_a_sync_that_fails_reports_types_to_the_counters() -> None:
    def refuse(*_args: object) -> NoReturn:
        raise RuntimeError(QUOTED)

    workspace = SimpleNamespace(
        database=SimpleNamespace(get_synced_database_table=refuse),
        postgres=SimpleNamespace(get_synced_table=refuse),
        pipelines=SimpleNamespace(start_update=refuse),
    )
    failed = sync_tables(workspace, ["a.b.c"])
    assert failed == ["a.b.c: provisioned: RuntimeError; autoscaling: RuntimeError"]
    for sync, said in ((lambda: failed, failed[0]), (refuse, "RuntimeError")):
        accelerator = Accelerator(Store("h", "d", "s"), sync=sync, spawn=lambda job: job())
        accelerator.after_write()
        assert accelerator.snapshot()["last_error"] == said
