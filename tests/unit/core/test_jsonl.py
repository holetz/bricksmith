"""The file logs keep a row written after a cut line: each writer is the real one, and so is the reader if it exists."""

from __future__ import annotations

import json
import os
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from bricksmith._jsonl import lines, new_line
from bricksmith.dab.genie_retire import Plan, retire
from bricksmith.errors import ValidationError
from bricksmith.mcp.usage import UsageLog
from bricksmith.monitor.cli import load_rows
from bricksmith.ops.adapters import FileAdapter
from bricksmith.ops.events import RUN_STARTED, Event
from bricksmith.ops.runlog import RunLogSink, read_runs
from bricksmith.platformkb.model import Record
from bricksmith.platformkb.store import Store
from bricksmith.platformkb.triage import Triage, TriageEntry
from bricksmith.portal.genie.triage import TriageStore, make_row
from bricksmith.publish.hold import FileNotifier, HoldRecord, notice_for
from bricksmith.routines.ledger import JsonlLedgerStore, LedgerEntry

if TYPE_CHECKING:
    from collections.abc import Callable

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


#: The three characters that end a line for ``str.splitlines`` and not for a JSON-lines file.
BREAKS = "a\u2028b\u2029c\x85d"


def _record(identifier: str) -> Record:
    return Record(identifier, "s", BREAKS, "https://example.invalid", "2026-01-01", (), "ga", None, "", "2026-01-01")


def test_the_platform_records_with_line_separators_are_read_and_added_to(tmp_path: Path) -> None:
    Store(tmp_path).append([_record("one")])
    Store(tmp_path).append([_record("two")])
    assert [record.title for record in Store(tmp_path).load()] == [BREAKS, BREAKS]


def test_a_finding_with_line_separators_in_its_note_is_read(tmp_path: Path) -> None:
    Triage(tmp_path).append([TriageEntry("r", "i", "ack", BREAKS, "2026-01-01")])
    assert Triage(tmp_path).load()["r", "i"].note == BREAKS


def test_a_run_of_the_ledger_and_a_data_file_keep_line_separators(tmp_path: Path) -> None:
    ledger = tmp_path / "ledger.jsonl"
    row = LedgerEntry("r", "a", "b", "ok", summary=BREAKS)
    ledger.write_text(json.dumps(row.to_dict(), ensure_ascii=False) + "\r\n", encoding="utf-8", newline="")
    assert JsonlLedgerStore(ledger).entries("r") == [row]
    data = tmp_path / "data.jsonl"
    data.write_text(json.dumps({"q": BREAKS}, ensure_ascii=False) + "\n\n", encoding="utf-8")
    assert load_rows(str(data)) == [{"q": BREAKS}]
    assert lines(data)[1:] == ["", ""]


def test_a_finding_file_cut_inside_a_character_is_refused_as_unreadable(tmp_path: Path) -> None:
    path = _findings(tmp_path, "first")
    before = path.read_bytes() + b'{"note": "\xc3'
    path.write_bytes(before)
    with pytest.raises(ValidationError, match=r"^triage\.jsonl is not UTF-8 text$"):
        _findings(tmp_path, "second")
    assert path.read_bytes() == before


#: The writers that take any path as their log.
ANY_PATH: dict[str, Callable[[Path], None]] = {
    "held": lambda path: FileNotifier(path).send(notice_for(HoldRecord("f" * 64, "g", "g", (), ()))),
    "usage": lambda path: UsageLog(path).record("t", [], ok=True, seconds=0),
    "events": lambda path: RunLogSink(path).emit(Event(RUN_STARTED, "r", "p")),
    "alerts": lambda path: FileAdapter(path).deliver({"name": "a"}),
}


@pytest.mark.parametrize("name", list(ANY_PATH))
def test_a_log_that_cannot_be_looked_at_is_still_written(tmp_path: Path, name: str) -> None:
    write = ANY_PATH[name]
    write(Path(os.devnull))

    hidden = tmp_path / "write-only.jsonl"
    hidden.touch()
    hidden.chmod(0o200)
    write(hidden)
    write(hidden)
    hidden.chmod(0o600)
    assert len(hidden.read_bytes().splitlines()) == 2

    pipe = tmp_path / "pipe"
    os.mkfifo(pipe)
    got: list[bytes] = []
    reader = threading.Thread(target=lambda: got.append(pipe.read_bytes()), daemon=True)
    reader.start()
    write(pipe)
    reader.join(timeout=10)
    assert [data.count(b"\n") for data in got] == [1]
