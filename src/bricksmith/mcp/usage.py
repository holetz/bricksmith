"""The opt-in usage log of the MCP server: one JSON line per tool call, never the arguments' values or the answers.

A line records when a tool was called, which one, the names of the arguments given, the execution slice in force,
whether it answered or failed and how long it took. A failing log write is reported once on stderr and never changes a
tool's answer.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith._jsonl import new_line

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable


def _no_slice() -> str | None:
    return None


class UsageLog:
    """Append-only JSON-lines log of tool calls at ``path``."""

    def __init__(
        self,
        path: Path | str,
        *,
        label: Callable[[], str | None] = _no_slice,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """Keep the file, the source of the slice label and the clock; nothing is written until a call is recorded."""
        self.path = Path(path)
        self._label = label
        self._clock = clock
        self._warned = False

    def _slice(self) -> str | None:
        try:
            return self._label()
        except Exception:  # noqa: BLE001 - the slice failing is the tool's error, not the log's
            return None

    def record(self, tool: str, arguments: Iterable[str], *, ok: bool, seconds: float) -> None:
        """Append one line for a finished call."""
        line = {
            "ts": self._clock().isoformat(),
            "tool": tool,
            "arguments": sorted(arguments),
            "slice": self._slice(),
            "ok": ok,
            "ms": round(seconds * 1000),
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(new_line(self.path) + json.dumps(line, sort_keys=True) + "\n")
        except OSError as error:
            if not self._warned:
                self._warned = True
                sys.stderr.write(f"bricksmith-mcp: usage log {self.path} is not writable: {error}\n")


__all__ = ["UsageLog"]
