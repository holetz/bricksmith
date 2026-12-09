"""bricksmith milestone: declare and undo preview unless --apply; status exits 4 naming what --require misses."""

from __future__ import annotations

import json

import pytest

from bricksmith.cli.main import main
from bricksmith.errors import EXIT_OK, EXIT_VALIDATION
from bricksmith.runner import milestone_cli
from bricksmith.runner.milestones import DECLARE, UNDO, MemoryMilestoneLedger, MilestoneEntry, standing

ARGS = ["--table", "main.ops.milestones", "--period", "2026-11"]


@pytest.fixture
def ledger(monkeypatch: pytest.MonkeyPatch) -> MemoryMilestoneLedger:
    found = MemoryMilestoneLedger()
    monkeypatch.setattr(milestone_cli, "ledger_factory", lambda _: found)
    monkeypatch.setattr(milestone_cli, "identity_factory", lambda _: "ana@example.com")
    return found


def run(*argv: str) -> int:
    return main(["milestone", *argv])


def test_declare_previews_without_apply(ledger: MemoryMilestoneLedger, capsys: pytest.CaptureFixture[str]) -> None:
    code = run("declare", *ARGS, "--milestone", "inputs-ready", "--evidence", "all inputs landed", "--json")

    assert code == EXIT_OK
    assert ledger.entries("2026-11") == []
    payload = json.loads(capsys.readouterr().out)
    assert payload["applied"] is False
    assert payload["entry"]["author"] == "ana@example.com"


def test_declare_and_undo_append_with_apply(ledger: MemoryMilestoneLedger) -> None:
    assert run("declare", *ARGS, "--milestone", "inputs-ready", "--evidence", "landed", "--apply") == EXIT_OK
    assert run("undo", *ARGS, "--milestone", "inputs-ready", "--reason", "late file", "--author", "bia", "--apply") == 0

    entries = ledger.entries("2026-11")
    assert [(e.action, e.author) for e in entries] == [(DECLARE, "ana@example.com"), (UNDO, "bia")]
    assert entries[1].undoes == entries[0].entry_id
    assert standing(entries) == {}


def test_undo_of_a_milestone_that_does_not_stand_exits_4(
    ledger: MemoryMilestoneLedger, capsys: pytest.CaptureFixture[str]
) -> None:
    code = run("undo", *ARGS, "--milestone", "inputs-ready", "--reason", "r", "--apply")

    assert code == EXIT_VALIDATION
    assert "nothing to undo" in capsys.readouterr().err
    assert ledger.entries("2026-11") == []


def test_status_lists_standing_milestones(ledger: MemoryMilestoneLedger, capsys: pytest.CaptureFixture[str]) -> None:
    run("declare", *ARGS, "--milestone", "inputs-ready", "--evidence", "landed", "--apply")
    capsys.readouterr()

    code = run("status", *ARGS, "--require", "inputs-ready", "--json")

    assert code == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert list(payload["standing"]) == ["inputs-ready"]
    assert payload["missing"] == []
    assert len(payload["entries"]) == len(ledger.entries("2026-11")) == 1


def test_status_exits_4_naming_every_missing_required_milestone(
    ledger: MemoryMilestoneLedger, capsys: pytest.CaptureFixture[str]
) -> None:
    run("declare", *ARGS, "--milestone", "inputs-ready", "--evidence", "landed", "--apply")
    capsys.readouterr()

    code = run("status", *ARGS, "--require", "reviewed", "--require", "inputs-ready", "--require", "published")

    assert code == EXIT_VALIDATION
    out = capsys.readouterr().out
    assert "missing: reviewed, published" in out
    assert "standing: inputs-ready" in out
    assert len(ledger.entries("2026-11")) == 1


def test_status_of_an_empty_period(ledger: MemoryMilestoneLedger, capsys: pytest.CaptureFixture[str]) -> None:
    assert run("status", *ARGS) == EXIT_OK
    assert "no milestone entries for period 2026-11" in capsys.readouterr().out
    assert ledger.entries("2026-11") == []


def test_status_folds_in_the_store_order_so_it_agrees_with_the_gate(
    ledger: MemoryMilestoneLedger, capsys: pytest.CaptureFixture[str]
) -> None:
    for entry in (
        MilestoneEntry("2026-11", "inputs-ready", DECLARE, "ana", 100.0, "e", "d1"),
        MilestoneEntry("2026-11", "inputs-ready", UNDO, "bia", 110.0, "wrong", "u1", undoes="d1"),
        MilestoneEntry("2026-11", "inputs-ready", DECLARE, "ana", 90.0, "e", "d2"),
    ):
        ledger.append(entry)

    code = run("status", *ARGS, "--require", "inputs-ready", "--json")

    assert code == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["standing"]["inputs-ready"]["entry_id"] == "d2"
    assert payload["missing"] == []
