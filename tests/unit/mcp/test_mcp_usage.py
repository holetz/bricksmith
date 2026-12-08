"""The usage log: one line per call, names only, a failing write never raises."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from bricksmith.mcp.usage import UsageLog

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)


def test_each_call_appends_one_line_with_argument_names_only(tmp_path: Path) -> None:
    log = UsageLog(tmp_path / "logs" / "usage.jsonl", label=lambda: "region=north", clock=lambda: NOW)
    log.record("query", ["sql", "limit"], ok=True, seconds=0.0123)
    log.record("table_export", ["table"], ok=False, seconds=1.0)
    lines = [json.loads(x) for x in (tmp_path / "logs" / "usage.jsonl").read_text(encoding="utf-8").splitlines()]
    assert lines[0] == {"ts": "2026-03-01T12:00:00+00:00", "tool": "query", "arguments": ["limit", "sql"],
                        "slice": "region=north", "ok": True, "ms": 12}  # fmt: skip
    assert lines[1]["ok"] is False
    assert len(lines) == 2


def test_a_failing_slice_label_is_logged_as_null(tmp_path: Path) -> None:
    def broken() -> str | None:
        msg = "no selection"
        raise RuntimeError(msg)

    log = UsageLog(tmp_path / "u.jsonl", label=broken, clock=lambda: NOW)
    log.record("graph_lookup", [], ok=True, seconds=0)
    assert json.loads((tmp_path / "u.jsonl").read_text(encoding="utf-8"))["slice"] is None


def test_an_unwritable_log_warns_once_and_does_not_raise(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    log = UsageLog(blocker / "usage.jsonl")
    log.record("query", [], ok=True, seconds=0)
    log.record("query", [], ok=True, seconds=0)
    assert capsys.readouterr().err.count("not writable") == 1
