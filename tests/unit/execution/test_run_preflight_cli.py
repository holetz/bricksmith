"""bricksmith run preflight: the queue preflight from the command line, metadata only."""

from __future__ import annotations

import json
import textwrap
from typing import TYPE_CHECKING

import pytest

from bricksmith.cli.main import main
from bricksmith.context import ExecutionContext
from bricksmith.errors import EXIT_OK, EXIT_VALIDATION, MissingExtraError
from bricksmith.runner import InMemoryTableIO, queue_preflight_uc, service, validate
from bricksmith.runner import cli as run_cli
from bricksmith.runner import io as runner_io
from bricksmith.runner.queue_preflight import Access

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

CTX = ExecutionContext(environment="test", parameters={})
PROJECT = """
    from bricksmith.tasks import OverwriteTable


    class Ledger(OverwriteTable):
        schema = {"id": "bigint", "amount": "double"}

        def build(self, ctx):
            ctx.read_external("fed.books.entries")
            raise AssertionError("the preflight never builds")


    class Totals(OverwriteTable):
        schema = {"id": "bigint"}

        def build(self, ctx):
            raise AssertionError("the preflight never builds")
"""
LEDGER = "main.books.ledger"
TOTALS = "main.books.totals"


@pytest.fixture
def run_preflight_cli_root(tmp_path: Path) -> Path:
    path = tmp_path / "catalogs/main/books/tables.py"
    path.parent.mkdir(parents=True)
    path.write_text(textwrap.dedent(PROJECT), encoding="utf-8")
    return tmp_path


class Columns:
    def __init__(self, tables: Mapping[str, Mapping[str, str]]) -> None:
        self.tables = tables

    def columns(self, physical: str) -> Mapping[str, str] | None:
        return self.tables.get(physical)


class Connections:
    def __init__(self, *, allowed: bool) -> None:
        self.allowed = allowed

    def connection_for(self, physical: str) -> str | None:
        return "books_db" if physical.startswith("fed.") else None

    def check(self, connection: str) -> Access:  # noqa: ARG002 - interface
        return Access(self.allowed, "runner@example.test", "" if self.allowed else "needs USE_CONNECTION; holds none")


def run(
    monkeypatch: pytest.MonkeyPatch,
    run_preflight_cli_root: Path,
    *argv: str,
    tables: Mapping[str, Mapping[str, str]] | None,
    access: Connections | Exception,
) -> int:
    monkeypatch.setattr(service, "context_from_args", lambda _: CTX)
    monkeypatch.setattr(run_cli, "context_from_args", lambda _: CTX)
    monkeypatch.setattr(runner_io, "default_table_io", lambda *_, **__: InMemoryTableIO())
    monkeypatch.setattr(validate, "reader_for", lambda _: None if tables is None else Columns(tables))

    def connect(_: ExecutionContext) -> Connections:
        if isinstance(access, Exception):
            raise access
        return access

    monkeypatch.setattr(queue_preflight_uc, "connect", connect)
    return main(["run", "preflight", "--project", str(run_preflight_cli_root), *argv])


MATCHING = {LEDGER: {"id": "bigint", "amount": "double"}, TOTALS: {"id": "bigint"}}


def test_a_clean_plan_prints_ok_and_exits_zero(
    run_preflight_cli_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(monkeypatch, run_preflight_cli_root, tables=MATCHING, access=Connections(allowed=True)) == EXIT_OK
    assert capsys.readouterr().out.strip() == "ok"


def test_findings_name_task_column_and_connection_as_json(
    run_preflight_cli_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    tables = {**MATCHING, TOTALS: {"id": "string"}}
    code = run(monkeypatch, run_preflight_cli_root, "--json", tables=tables, access=Connections(allowed=False))
    assert code == EXIT_VALIDATION
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert [(f["task_id"], f["kind"], f["subject"]) for f in payload["findings"]] == [
        (TOTALS, "schema", TOTALS),
        (LEDGER, "connection", "books_db"),
    ]
    assert payload["findings"][0]["cause"] == "wrong type: id (declared bigint, table string)"
    assert "runner@example.test cannot use connection books_db" in payload["findings"][1]["cause"]


def test_the_selection_limits_what_is_checked(
    run_preflight_cli_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    tables = {**MATCHING, LEDGER: {"id": "int"}}
    assert (
        run(monkeypatch, run_preflight_cli_root, "--task", TOTALS, tables=tables, access=RuntimeError("never asked"))
        == EXIT_OK
    )
    assert capsys.readouterr().out.strip() == "ok"


def test_without_a_workspace_or_spark_the_sides_are_not_checked(
    run_preflight_cli_root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code = run(monkeypatch, run_preflight_cli_root, tables=None, access=MissingExtraError("install bricksmith[sdk]"))
    assert code == EXIT_OK
    assert capsys.readouterr().out.splitlines() == [
        "not-checked  schema: no live schema reader was given",
        "not-checked  connection: no connection access was given",
    ]
