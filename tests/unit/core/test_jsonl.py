"""The file logs keep a row written after a cut line: each writer is the real one, and so is the reader if it exists."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith._jsonl import new_line
from bricksmith.dab.genie_retire import Plan, retire
from bricksmith.errors import ValidationError
from bricksmith.mcp.usage import UsageLog
from bricksmith.ops.adapters import FileAdapter
from bricksmith.ops.events import RUN_STARTED, Event
from bricksmith.ops.runlog import RunLogSink, read_runs
from bricksmith.platformkb.triage import Triage, TriageEntry
from bricksmith.portal.genie.triage import TriageStore, make_row
from bricksmith.publish.hold import FileNotifier, HoldRecord, notice_for
from bricksmith.routines.ledger import JsonlLedgerStore, LedgerEntry

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    Writer = Callable[[Path, str], Path]

#: What a writer that died leaves: the start of a row, cut inside a UTF-8 character, or a whole row with no newline.
CUTS = {
    "half-line": lambda data: data + b'{"note": "\xc3',
    "no-newline": lambda data: data.removesuffix(b"\n"),
}


class _Port:
    def read(self, space_id: str) -> dict[str, Any]:
        return {"space_id": space_id, "title": "t"}

    def trash(self, space_id: str) -> None:
        pass


def _genie(root: Path, name: str) -> Path:
    store = TriageStore(root / "genie.jsonl")
    store.append(
        make_row(space="s", conversation="c", message=name, cls="join", decision="fix", note="", spec="", by="a")
    )
    return store.path


def _ledger(root: Path, name: str) -> Path:
    JsonlLedgerStore(root / "ledger.jsonl").append(LedgerEntry(name, "a", "b", "ok"))
    return root / "ledger.jsonl"


def _findings(root: Path, name: str) -> Path:
    Triage(root).append([TriageEntry(name, "i", "ack", "", "2026-01-01")])
    return root / "triage.jsonl"


def _retired(root: Path, name: str) -> Path:
    plan = Plan("agent", name, root / ".bricksmith" / "exports" / name)
    return retire(root, plan, _Port(), now=datetime(2026, 1, 1, tzinfo=UTC))  # type: ignore[arg-type]


def _held(root: Path, name: str) -> Path:
    FileNotifier(root / "notices.jsonl").send(notice_for(HoldRecord("f" * 64, name, "g", (), ())))
    return root / "notices.jsonl"


def _usage(root: Path, name: str) -> Path:
    UsageLog(root / "usage.jsonl").record(name, [], ok=True, seconds=0)
    return root / "usage.jsonl"


def _events(root: Path, name: str) -> Path:
    RunLogSink(root / "events.jsonl").emit(Event(RUN_STARTED, name, "p", time="2026-01-01T00:00:00"))
    return root / "events.jsonl"


def _alerts(root: Path, name: str) -> Path:
    FileAdapter(root / "alerts.jsonl").deliver({"name": name})
    return root / "alerts.jsonl"


WRITERS: list[Writer] = [_genie, _ledger, _findings, _retired, _held, _usage, _events, _alerts]


def _found(path: Path, name: str) -> bool:
    """Whether a line of the file is a JSON row that holds ``name``."""
    for line in path.read_bytes().split(b"\n"):
        try:
            if f'"{name}"' in json.dumps(json.loads(line.decode("utf-8"))):
                return True
        except ValueError:
            continue
    return False


@pytest.mark.parametrize("cut", list(CUTS))
@pytest.mark.parametrize("write", [w for w in WRITERS if w is not _findings], ids=lambda w: w.__name__[1:])
def test_a_row_written_after_a_cut_line_is_read(tmp_path: Path, write: Writer, cut: str) -> None:
    path = write(tmp_path, "first")
    before = CUTS[cut](path.read_bytes())
    path.write_bytes(before)
    write(tmp_path, "second")
    assert path.read_bytes().startswith(before + b"\n")
    assert _found(path, "second")


def test_the_genie_and_run_log_readers_return_the_row_after_a_cut_line(tmp_path: Path) -> None:
    for write in (_genie, _events):
        path = write(tmp_path, "first")
        path.write_bytes(path.read_bytes().removesuffix(b"\n"))
        write(tmp_path, "second")
    assert [row["message"] for row in TriageStore(tmp_path / "genie.jsonl").rows()] == ["first", "second"]
    assert read_runs(tmp_path / "events.jsonl").get("second") is not None


def test_a_finding_appended_after_a_line_with_no_newline_is_read(tmp_path: Path) -> None:
    path = _findings(tmp_path, "first")
    path.write_bytes(path.read_bytes().removesuffix(b"\n"))
    _findings(tmp_path, "second")
    assert sorted(record for record, _ in Triage(tmp_path).load()) == ["first", "second"]


def test_a_finding_is_refused_after_a_half_line_and_the_file_is_left_alone(tmp_path: Path) -> None:
    path = _findings(tmp_path, "first")
    before = path.read_bytes() + b'{"record": "x'
    path.write_bytes(before)
    with pytest.raises(ValidationError):
        _findings(tmp_path, "second")
    assert path.read_bytes() == before


@pytest.mark.parametrize("write", WRITERS, ids=lambda w: w.__name__[1:])
def test_no_blank_line_in_a_new_an_empty_or_a_well_ended_file(tmp_path: Path, write: Writer) -> None:
    path = write(tmp_path, "first")
    path.write_bytes(b"")
    write(tmp_path, "second")
    write(tmp_path, "third")
    assert [bool(line) for line in path.read_bytes().split(b"\n")] == [True, True, False]


def test_what_needs_a_new_line(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    assert new_line(path) == ""
    for data, expected in ((b"", ""), (b"{}\n", ""), (b"{}\r\n", ""), (b"{}", "\n"), (b"{}\r", "\n")):
        path.write_bytes(data)
        assert new_line(path) == expected
    assert new_line(tmp_path) == ""
