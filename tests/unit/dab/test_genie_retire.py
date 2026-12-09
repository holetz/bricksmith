"""Retiring a Genie agent on synthetic projects with an in-memory port: preview, export order, trash and record."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.cli.main import main
from bricksmith.dab import genie_retire as retirement
from bricksmith.dab.genie_quality import RemoteSpace
from bricksmith.errors import UsageError, ValidationError

if TYPE_CHECKING:
    from pathlib import Path

NOW = datetime(2026, 12, 8, 12, 0, 5, tzinfo=UTC)
BODY = {"version": 2, "data_sources": {"tables": [{"identifier": "main.sales.orders"}]}}
DOCUMENT: dict[str, Any] = {"title": "Sales", "warehouse_id": "w1", "serialized_space": json.dumps(BODY)}


class FakePort:
    def __init__(
        self,
        document: dict[str, Any] | None = None,
        spaces: list[RemoteSpace] | None = None,
        *,
        trash_fails: bool = False,
    ) -> None:
        self.document = DOCUMENT if document is None else document
        self._spaces = spaces if spaces is not None else [RemoteSpace("s1", "Sales")]
        self.trash_fails = trash_fails
        self.trashed: list[str] = []

    def spaces(self) -> list[RemoteSpace]:
        return self._spaces

    def read(self, space_id: str) -> dict[str, Any]:  # noqa: ARG002
        return self.document

    def trash(self, space_id: str) -> None:
        if self.trash_fails:
            msg = "trash refused"
            raise RuntimeError(msg)
        self.trashed.append(space_id)


def history_with_run(root: Path) -> Path:
    history = root / ".bricksmith" / "genie" / "sales"
    history.mkdir(parents=True)
    (history / "20261201T100000Z-r1.json").write_text('{"run_id": "r1", "status": "DONE"}', encoding="utf-8")
    return history


MESSAGES = [{"space_id": "s1", "question": "q1"}, {"space_id": "s2", "question": "other"}]


def test_the_plan_counts_what_it_would_export_and_writes_nothing(tmp_path: Path) -> None:
    plan = retirement.plan_retirement(
        tmp_path, "sales", "s1", history=history_with_run(tmp_path), messages=MESSAGES, now=NOW
    )
    shape = plan.to_dict(tmp_path)
    assert shape["directory"] == ".bricksmith/genie/sales/retired/20261208T120005Z"
    assert shape["benchmark_runs"] == 1
    assert shape["messages"] == 1
    assert shape["will_write"] == ["agent.json", "declaration.py", "benchmarks/", "usage.jsonl"]
    assert not plan.directory.exists()


def test_retire_exports_then_trashes_then_records(tmp_path: Path) -> None:
    plan = retirement.plan_retirement(
        tmp_path, "sales", "s1", history=history_with_run(tmp_path), messages=MESSAGES, now=NOW
    )
    port = FakePort()
    record = retirement.retire(tmp_path, plan, port, MESSAGES, now=NOW)
    assert port.trashed == ["s1"]
    assert json.loads((plan.directory / "agent.json").read_text(encoding="utf-8"))["title"] == "Sales"
    assert "GenieSpaceSpec" in (plan.directory / "declaration.py").read_text(encoding="utf-8")
    assert (plan.directory / "benchmarks" / "20261201T100000Z-r1.json").is_file()
    assert [json.loads(line)["question"] for line in (plan.directory / "usage.jsonl").read_text().splitlines()] == [
        "q1"
    ]
    (line,) = record.read_text(encoding="utf-8").splitlines()
    assert json.loads(line) == {
        "agent": "sales",
        "date": "2026-12-08",
        "export": ".bricksmith/genie/sales/retired/20261208T120005Z",
        "space_id": "s1",
        "trashed": True,
    }


def test_a_body_that_does_not_import_is_exported_raw_with_the_reason(tmp_path: Path) -> None:
    plan = retirement.plan_retirement(tmp_path, "sales", "s1", history=tmp_path / "none", now=NOW)
    retirement.retire(tmp_path, plan, FakePort({"title": "Sales", "serialized_space": "not json"}), now=NOW)
    assert "did not import" in (plan.directory / "declaration.py").read_text(encoding="utf-8")
    assert not (plan.directory / "usage.jsonl").exists()


def test_an_empty_body_or_a_taken_directory_stops_before_the_trash(tmp_path: Path) -> None:
    plan = retirement.plan_retirement(tmp_path, "sales", "s1", history=tmp_path / "none", now=NOW)
    port = FakePort({})
    with pytest.raises(ValidationError, match="returned no body"):
        retirement.retire(tmp_path, plan, port, now=NOW)
    plan.directory.mkdir(parents=True)
    with pytest.raises(UsageError, match="already exists"):
        retirement.retire(tmp_path, plan, FakePort(), now=NOW)
    assert port.trashed == []


def test_a_failed_trash_keeps_the_export_and_writes_no_record(tmp_path: Path) -> None:
    plan = retirement.plan_retirement(tmp_path, "sales", "s1", history=tmp_path / "none", now=NOW)
    with pytest.raises(RuntimeError, match="trash refused"):
        retirement.retire(tmp_path, plan, FakePort(trash_fails=True), now=NOW)
    assert (plan.directory / "agent.json").is_file()
    assert not (tmp_path / ".bricksmith" / "genie" / retirement.RECORD).exists()


def test_resolve_prefers_the_id_and_refuses_no_match_or_ambiguity() -> None:
    port = FakePort(spaces=[RemoteSpace("s1", "Sales"), RemoteSpace("s2", "Sales"), RemoteSpace("s3", "Ops")])
    assert retirement.resolve(port, "Sales", "given") == "given"
    assert retirement.resolve(port, "Ops", None) == "s3"
    with pytest.raises(UsageError, match="2 deployed agents are titled"):
        retirement.resolve(port, "Sales", None)
    with pytest.raises(UsageError, match="no deployed agent is titled"):
        retirement.resolve(port, "Gone", None)


def test_sdk_adapter_trashes_through_the_genie_api() -> None:
    calls: list[str] = []
    client = SimpleNamespace(genie=SimpleNamespace(trash_space=calls.append))
    retirement.SdkRetirement(client).trash("s1")
    assert calls == ["s1"]


SPACES = """
from bricksmith.dab.genie import GenieSpaceSpec, TableSource

SALES = GenieSpaceSpec(key="sales", title="Sales", warehouse_id="w1", sources=(TableSource(task="main.sales.orders"),))
"""
TASK = """
from bricksmith.tasks import Task
class Orders(Task):
    outputs = "orders"
    def run(self, ctx): ...
"""


@pytest.fixture
def genie_retire_declared(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key in ("BRICKSMITH_TARGET", "BRICKSMITH_TEST_ENV", "DATABRICKS_HOST", "DATABRICKS_CONFIG_PROFILE"):
        monkeypatch.delenv(key, raising=False)
    for relative, text in {"catalogs/main/sales/orders.py": TASK, "genie/spaces.py": SPACES}.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    toml = '[tasks]\nroot = "catalogs"\n[bundle]\ngenie_spaces = ["genie/spaces.py"]\n'
    (tmp_path / "bricksmith.toml").write_text(toml, encoding="utf-8")
    return tmp_path


def run_cli(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], port: FakePort, *flags: str
) -> tuple[int, dict[str, Any]]:
    monkeypatch.setattr(retirement, "connect", lambda context: port)  # noqa: ARG005
    code = main(["--profile", "p", "--json", "bundle", "genie-retire", "sales", "--project", str(root), *flags])
    return code, json.loads(capsys.readouterr().out)


def test_cli_previews_by_default_and_trashes_nothing(
    genie_retire_declared: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    port = FakePort()
    code, payload = run_cli(genie_retire_declared, monkeypatch, capsys, port)
    assert code == 0
    assert payload["applied"] is False
    assert payload["space_id"] == "s1"
    assert port.trashed == []
    assert not (genie_retire_declared / ".bricksmith" / "genie" / "sales" / "retired").exists()


def test_cli_apply_exports_trashes_and_records(
    genie_retire_declared: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    port = FakePort()
    code, payload = run_cli(genie_retire_declared, monkeypatch, capsys, port, "--apply")
    assert code == 0
    assert payload["applied"] is True
    assert port.trashed == ["s1"]
    assert (genie_retire_declared / payload["directory"] / "agent.json").is_file()
    assert (genie_retire_declared / ".bricksmith" / "genie" / retirement.RECORD).is_file()
