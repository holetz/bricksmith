"""The ``routine`` command group: list, plan, run and status, their ledger lines and exit codes."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith.cli.main import main
from bricksmith.routines import cli as routine_cli
from bricksmith.routines.ledger import JsonlLedgerStore
from bricksmith.routines.model import RoutineContext, RoutineFinding, RoutineResult

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

TOML = (
    '[routines.doctor]\nevery = "7d"\n\n'
    '[routines.off]\nevery = "1d"\nenabled = false\nuse = "tests.unit.routines.test_cli:ok"\n'
)
NOW = "2026-03-10T12:00:00+00:00"


def ok(_context: RoutineContext) -> RoutineResult:
    return RoutineResult("ok", (), (), "fine")


def noisy(_context: RoutineContext) -> RoutineResult:
    return RoutineResult("failed", (RoutineFinding("N1", "critical", "s", "bad"),), (), "bad")


def boom(_context: RoutineContext) -> RoutineResult:
    msg = "no"
    raise RuntimeError(msg)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "bricksmith.toml").write_text(TOML, encoding="utf-8")
    return tmp_path


def run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = main(list(args))
    out = capsys.readouterr()
    return code, out.out, out.err


def test_list_prints_every_declared_routine_and_is_stable_json(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = run(capsys, "routine", "list", "--project", str(project))
    assert code == 0
    assert "doctor" in out
    assert "bricksmith.routines.registry:doctor" in out
    assert "disabled" in out
    code, out, _ = run(capsys, "routine", "list", "--project", str(project), "--json")
    data = json.loads(out)
    assert [r["name"] for r in data["routines"]] == ["doctor", "off"]
    assert out == json.dumps(data, indent=2, sort_keys=True) + "\n"


def test_list_refuses_an_unknown_routine_and_an_unknown_key(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "bricksmith.toml").write_text('[routines.nope]\nevery = "1d"\n', encoding="utf-8")
    code, _, err = run(capsys, "routine", "list", "--project", str(tmp_path))
    assert (code, "validation_error" in err) == (4, True)
    (tmp_path / "bricksmith.toml").write_text('[routines.doctor]\nevery = "1d"\nwhen = 1\n', encoding="utf-8")
    code, _, err = run(capsys, "routine", "list", "--project", str(tmp_path))
    assert (code, "validation_error" in err) == (4, True)


def test_plan_names_the_ledger_and_refuses_an_unknown_name(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run(capsys, "routine", "plan", "doctor", "--project", str(project), "--json")
    data = json.loads(out)
    assert code == 0
    assert data["read_only"] is True
    assert data["writes"] == [str(project / ".bricksmith" / "routines" / "ledger.jsonl")]
    code, _, err = run(capsys, "routine", "plan", "ghost", "--project", str(project))
    assert (code, "validation_error" in err) == (4, True)


def test_run_appends_one_line_per_run(
    project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("bricksmith.routines.registry.BUILTINS", {"doctor": "tests.unit.routines.test_cli:ok"})
    monkeypatch.setattr("bricksmith.routines.config.BUILTINS", {"doctor": "tests.unit.routines.test_cli:ok"})
    store = JsonlLedgerStore.for_project(project)
    for count in (1, 2):
        code, _, _ = run(capsys, "routine", "run", "doctor", "--project", str(project), "--now", NOW)
        assert code == 0
        assert len(store.entries("doctor")) == count


def test_a_failing_routine_exits_4_and_a_raising_one_is_unknown(
    project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    for target, state in (("noisy", "failed"), ("boom", "unknown")):
        impl = {"doctor": f"tests.unit.routines.test_cli:{target}"}
        monkeypatch.setattr("bricksmith.routines.registry.BUILTINS", impl)
        monkeypatch.setattr("bricksmith.routines.config.BUILTINS", impl)
        code, out, _ = run(capsys, "routine", "run", "doctor", "--project", str(project), "--json")
        assert code == 4
        assert json.loads(out)["runs"][0]["result"]["state"] == state
    last = JsonlLedgerStore.for_project(project).last("doctor")
    assert last is not None
    assert (last.state, last.error) == ("unknown", "RuntimeError")


def test_run_needs_exactly_one_selection(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = run(capsys, "routine", "run", "--project", str(project))
    assert (code, "usage_error" in err) == (2, True)
    code, _, err = run(capsys, "routine", "run", "doctor", "--all", "--project", str(project))
    assert code == 2


def test_run_all_and_due_skip_disabled_routines(
    project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("bricksmith.routines.registry.BUILTINS", {"doctor": "tests.unit.routines.test_cli:ok"})
    monkeypatch.setattr("bricksmith.routines.config.BUILTINS", {"doctor": "tests.unit.routines.test_cli:ok"})
    args = ("--project", str(project), "--now", NOW, "--json")
    _, out, _ = run(capsys, "routine", "run", "--due", *args)
    assert [r["entry"]["routine"] for r in json.loads(out)["runs"]] == ["doctor"]
    _, out, _ = run(capsys, "routine", "run", "--due", *args)
    assert json.loads(out)["runs"] == []
    _, out, _ = run(capsys, "routine", "run", "--all", *args)
    assert [r["entry"]["routine"] for r in json.loads(out)["runs"]] == ["doctor"]


def test_status_fails_on_overdue_when_never_run_and_when_old(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    args: tuple[str, ...] = ("routine", "status", "--project", str(project), "--now", NOW)
    assert run(capsys, *args)[0] == 0
    code, out, _ = run(capsys, *args, "--fail-on-overdue", "--json")
    assert code == 4
    data: dict[str, Any] = json.loads(out)
    assert [(s["name"], s["overdue"]) for s in data["routines"]] == [("doctor", True), ("off", True)]
    store = JsonlLedgerStore.for_project(project)
    from bricksmith.routines.ledger import LedgerEntry  # noqa: PLC0415

    store.append(LedgerEntry("doctor", "2026-03-01T00:00:00+00:00", "2026-03-01T00:00:00+00:00", "ok"))
    assert run(capsys, *args, "--fail-on-overdue")[0] == 4
    store.append(LedgerEntry("doctor", "2026-03-09T00:00:00+00:00", "2026-03-09T00:00:00+00:00", "ok"))
    assert run(capsys, *args, "--fail-on-overdue")[0] == 0


def test_notify_sends_alerts_through_the_factory(
    project: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from bricksmith.ops.notify import AlertNotifier  # noqa: PLC0415

    sent: list[dict[str, Any]] = []

    class Adapter:
        name = "x"

        def deliver(self, payload: Mapping[str, Any]) -> None:
            sent.append(dict(payload))

    impl = {"doctor": "tests.unit.routines.test_cli:noisy"}
    monkeypatch.setattr("bricksmith.routines.registry.BUILTINS", impl)
    monkeypatch.setattr("bricksmith.routines.config.BUILTINS", impl)
    monkeypatch.setattr(routine_cli, "notifier_factory", lambda _a: AlertNotifier([Adapter()]))
    code, _, _ = run(capsys, "routine", "run", "doctor", "--project", str(project), "--notify")
    assert code == 4
    assert [p["error_class"] for p in sent] == ["N1"]


@pytest.mark.parametrize(
    ("name", "destructive"),
    [("maintenance", False), ("sandbox-sweep", True), ("code-backup", False)],
)
def test_plan_reports_what_apply_writes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str, *, destructive: bool
) -> None:
    ledger = str(tmp_path / ".bricksmith" / "routines" / "ledger.jsonl")
    (tmp_path / "bricksmith.toml").write_text(f'[routines.{name}]\nevery = "1d"\n', encoding="utf-8")
    _, out, _ = run(capsys, "routine", "plan", name, "--project", str(tmp_path), "--json")
    data = json.loads(out)
    assert (data["read_only"], data["apply"], data["writes"], data["destructive"]) == (True, False, [ledger], [])
    (tmp_path / "bricksmith.toml").write_text(
        f'[routines.{name}]\nevery = "1d"\noptions = {{ apply = true }}\n', encoding="utf-8"
    )
    _, out, _ = run(capsys, "routine", "plan", name, "--project", str(tmp_path), "--json")
    data = json.loads(out)
    assert (data["read_only"], data["apply"]) == (False, True)
    assert data["writes"][0] == ledger
    assert len(data["writes"]) == 2
    assert bool(data["destructive"]) is destructive
    _, text, _ = run(capsys, "routine", "plan", name, "--project", str(tmp_path))
    assert "changes nothing" not in text
    assert "APPLY" in text


def test_plan_ignores_apply_on_a_routine_without_it_and_refuses_a_non_boolean(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "bricksmith.toml").write_text(
        '[routines.doctor]\nevery = "1d"\noptions = { apply = true }\n', encoding="utf-8"
    )
    _, out, _ = run(capsys, "routine", "plan", "doctor", "--project", str(tmp_path), "--json")
    assert json.loads(out)["read_only"] is True
    (tmp_path / "bricksmith.toml").write_text(
        '[routines.sandbox-sweep]\nevery = "1d"\noptions = { apply = "yes" }\n', encoding="utf-8"
    )
    code, _, err = run(capsys, "routine", "plan", "sandbox-sweep", "--project", str(tmp_path))
    assert (code, "validation_error" in err) == (4, True)
