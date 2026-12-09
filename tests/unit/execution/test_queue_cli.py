"""bricksmith queue status and reopen: a status writes nothing without --reap; a reopen previews unless --apply."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from bricksmith.cli.main import main
from bricksmith.errors import EXIT_OK, EXIT_USAGE, EXIT_VALIDATION
from bricksmith.runner import InMemoryTableIO, queue_cli
from bricksmith.runner.queue import BLOCKED, CLAIMED, FAILED, PENDING, SUSPECT, MemoryQueueStore, freeze_plan
from tests.unit.execution.test_task_queue import plan_of, task_file, tid, work, write_project

if TYPE_CHECKING:
    from pathlib import Path

ARGS = ["--table", "main.ops.task_queue", "--run-id", "run-1"]


@pytest.fixture
def queue_cli_store(monkeypatch: pytest.MonkeyPatch) -> MemoryQueueStore:
    found = MemoryQueueStore()
    monkeypatch.setattr(queue_cli, "store_factory", lambda _: found)
    return found


def states(queue_cli_store: MemoryQueueStore) -> dict[str, str]:
    return {r.task_id: r.state for r in queue_cli_store.rows("run-1")}


def failed_run(tmp_path: Path, queue_cli_store: MemoryQueueStore) -> None:
    """a -> b where a fails: a failed, b blocked."""
    failing = task_file("a").replace(
        "    def run(self, ctx):\n", "    def run(self, ctx):\n        raise RuntimeError('a broke')\n"
    )
    root = write_project(tmp_path, {"a": failing, "b": task_file("b", "a")})
    plan = plan_of(root)
    freeze_plan(plan, queue_cli_store, "run-1")
    work(plan, queue_cli_store, root, InMemoryTableIO())


def test_status_reports_and_writes_nothing_without_reap(
    tmp_path: Path, queue_cli_store: MemoryQueueStore, capsys: pytest.CaptureFixture[str]
) -> None:
    root = write_project(tmp_path, {"a": task_file("a"), "b": task_file("b")})
    freeze_plan(plan_of(root), queue_cli_store, "run-1", now=0.0)
    row = next(r for r in queue_cli_store.rows("run-1") if r.task_id == tid("a"))
    queue_cli_store.claim(row, now=1.0, owner="gone", fence="f", lease_until=2.0)
    before = queue_cli_store.rows("run-1")

    code = main(["queue", "status", *ARGS, "--project", str(tmp_path), "--budget", "10", "--json"])

    assert code == EXIT_OK
    assert queue_cli_store.rows("run-1") == before
    payload = json.loads(capsys.readouterr().out)
    assert payload["counts"] == {CLAIMED: 1, PENDING: 1}
    assert [c["task_id"] for c in payload["reap"]["changes"]] == [tid("a")]
    assert payload["reap"]["applied"] is False
    assert payload["budget"] == {"task": None, "queue": 10}


def test_status_with_reap_releases_dead_claims_to_suspect(
    tmp_path: Path, queue_cli_store: MemoryQueueStore, capsys: pytest.CaptureFixture[str]
) -> None:
    root = write_project(tmp_path, {"a": task_file("a")})
    freeze_plan(plan_of(root), queue_cli_store, "run-1", now=0.0)
    queue_cli_store.claim(queue_cli_store.rows("run-1")[0], now=1.0, owner="gone", fence="f", lease_until=2.0)

    code = main(["queue", "status", *ARGS, "--project", str(tmp_path), "--reap"])

    assert code == EXIT_OK
    assert states(queue_cli_store) == {tid("a"): SUSPECT}
    out = capsys.readouterr().out
    assert "reaped" in out
    assert "suspect" in out


def test_status_of_an_unknown_run_is_a_usage_error(queue_cli_store: MemoryQueueStore) -> None:
    assert main(["queue", "status", *ARGS]) == EXIT_USAGE
    assert queue_cli_store.rows("run-1") == []


def test_reopen_previews_by_default_and_applies_with_apply(
    tmp_path: Path, queue_cli_store: MemoryQueueStore, capsys: pytest.CaptureFixture[str]
) -> None:
    failed_run(tmp_path, queue_cli_store)
    assert states(queue_cli_store) == {tid("a"): FAILED, tid("b"): BLOCKED}

    assert main(["queue", "reopen", *ARGS, "--failed", "--blocked"]) == EXIT_OK
    assert states(queue_cli_store) == {tid("a"): FAILED, tid("b"): BLOCKED}
    assert "preview only" in capsys.readouterr().out

    assert main(["queue", "reopen", *ARGS, "--failed", "--blocked", "--apply", "--json"]) == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["applied"] is True
    assert states(queue_cli_store) == {tid("a"): PENDING, tid("b"): PENDING}


@pytest.mark.usefixtures("queue_cli_store")
def test_reopen_needs_a_state() -> None:
    assert main(["queue", "reopen", *ARGS]) == EXIT_USAGE


@pytest.mark.usefixtures("queue_cli_store")
def test_reopen_of_an_unknown_run_is_refused() -> None:
    assert main(["queue", "reopen", *ARGS, "--failed"]) == EXIT_VALIDATION
