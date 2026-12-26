"""Retire a deployed Genie agent: export what it was, trash it, record that it is gone.

:func:`plan_retirement` is the preview and writes nothing. :func:`retire` reads the deployed body, writes the export
(the raw body, the declaration it imports to, the stored benchmark runs and the agent's usage messages) and **only after
every export file is written and non-empty** moves the agent to the workspace trash and appends one line to the
retirement record. A failed read or export leaves the agent untouched; the trash is recoverable, nothing is purged.
:class:`SdkRetirement` adapts a Databricks ``WorkspaceClient``; tests use an in-memory fake.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final, Protocol

from bricksmith._jsonl import new_line
from bricksmith.dab import genie_import
from bricksmith.dab.genie_import import SdkAgentReader
from bricksmith.dab.genie_quality import RemoteSpace, SdkGenieQuality
from bricksmith.dab.jobs import Findings
from bricksmith.errors import ConfigError, UsageError, ValidationError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from bricksmith.context import ExecutionContext

STAMP: Final = "%Y%m%dT%H%M%SZ"
RECORD: Final = "retirements.jsonl"


class RetirementPort(Protocol):
    """What the retirement needs from a workspace."""

    def spaces(self) -> list[RemoteSpace]:
        """Return the deployed spaces."""
        ...

    def read(self, space_id: str) -> dict[str, Any]:
        """Return the Get Genie Space response of ``space_id``, ``serialized_space`` included."""
        ...

    def trash(self, space_id: str) -> None:
        """Move the space to the trash."""
        ...


def resolve(port: RetirementPort, title: str, space_id: str | None) -> str:
    """Return ``space_id`` when given, else the id of the one deployed agent titled ``title``."""
    if space_id:
        return space_id
    found = [space.id for space in port.spaces() if space.title == title]
    if len(found) == 1:
        return found[0]
    if not found:
        msg = f"no deployed agent is titled {title!r}; pass --space-id"
        raise UsageError(msg)
    msg = f"{len(found)} deployed agents are titled {title!r} ({', '.join(sorted(found))}); pass --space-id"
    raise UsageError(msg)


@dataclass(frozen=True)
class Plan:
    """What retiring one agent would write and trash."""

    agent: str
    space_id: str
    directory: Path
    benchmark_runs: tuple[Path, ...] = ()
    messages: int = 0

    def to_dict(self, root: Path) -> dict[str, Any]:
        """Return the JSON shape; paths are relative to the project ``root``."""
        return {
            "agent": self.agent,
            "benchmark_runs": len(self.benchmark_runs),
            "directory": self.directory.relative_to(root).as_posix(),
            "messages": self.messages,
            "space_id": self.space_id,
            "will_write": ["agent.json", "declaration.py", *(["benchmarks/"] if self.benchmark_runs else []),
                           *(["usage.jsonl"] if self.messages else [])],
            "will_trash": self.space_id,
        }  # fmt: skip

    def to_text(self, root: Path) -> str:
        """Return the plan as lines."""
        shape = self.to_dict(root)
        return "\n".join([
            f"retire genie agent {self.agent} ({self.space_id})",
            f"  export to {shape['directory']}: {', '.join(shape['will_write'])}",
            f"  then trash {self.space_id} and record it in {RECORD}",
        ])  # fmt: skip


def _mine(rows: Sequence[Mapping[str, Any]] | None, space_id: str) -> list[Mapping[str, Any]]:
    return [row for row in rows or () if str(row.get("space_id") or "") == space_id]


def plan_retirement(  # noqa: PLR0913 - the project, the agent, its id, the history, the rows and the clock
    root: Path,
    agent: str,
    space_id: str,
    *,
    history: Path,
    messages: Sequence[Mapping[str, Any]] | None = None,
    now: datetime | None = None,
) -> Plan:
    """Return the retirement plan for ``agent``; nothing is read from the workspace and nothing is written."""
    stamp = (now or datetime.now(UTC)).strftime(STAMP)
    runs = tuple(sorted(history.glob("*.json"))) if history.is_dir() else ()
    directory = root / ".bricksmith" / "genie" / agent / "retired" / stamp
    return Plan(agent, space_id, directory, runs, len(_mine(messages, space_id)))


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def export(plan: Plan, document: Mapping[str, Any], messages: Sequence[Mapping[str, Any]] | None) -> list[Path]:
    """Write the export of ``plan`` and return the files; refuse an export directory that already exists."""
    if plan.directory.exists():
        msg = f"{plan.directory} already exists; retire again in a second"
        raise UsageError(msg)
    written = []
    path = plan.directory / "agent.json"
    _write(path, json.dumps(document, indent=2, sort_keys=True, default=str) + "\n")
    written.append(path)
    findings = Findings()
    spec = genie_import.import_space(dict(document), findings, plan.agent)
    declaration = plan.directory / "declaration.py"
    if spec is None:
        reasons = "; ".join(item.text() for item in findings.items)
        _write(declaration, f'"""The deployed body did not import as a declaration: {reasons}"""\n')
    else:
        _write(declaration, genie_import.to_python(spec, f"retired space {plan.space_id}"))
    written.append(declaration)
    for run in plan.benchmark_runs:
        target = plan.directory / "benchmarks" / run.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(run, target)
        written.append(target)
    rows = _mine(messages, plan.space_id)
    if rows:
        usage = plan.directory / "usage.jsonl"
        _write(usage, "".join(json.dumps(dict(row), sort_keys=True, default=str) + "\n" for row in rows))
        written.append(usage)
    return written


def retire(
    root: Path,
    plan: Plan,
    port: RetirementPort,
    messages: Sequence[Mapping[str, Any]] | None = None,
    *,
    now: datetime | None = None,
) -> Path:
    """Export, then trash, then record; return the record file. The agent is trashed only after a complete export."""
    document = port.read(plan.space_id)
    if not isinstance(document, dict) or not document:
        msg = f"the deployed agent {plan.space_id} returned no body; nothing was exported or trashed"
        raise ValidationError(msg)
    written = export(plan, document, messages)
    empty = [path.name for path in written if not path.stat().st_size]
    if empty:
        msg = f"the export wrote empty files ({', '.join(empty)}); the agent was not trashed"
        raise ValidationError(msg)
    port.trash(plan.space_id)
    record = root / ".bricksmith" / "genie" / RECORD
    line = {
        "agent": plan.agent,
        "date": (now or datetime.now(UTC)).date().isoformat(),
        "export": plan.directory.relative_to(root).as_posix(),
        "space_id": plan.space_id,
        "trashed": True,
    }
    record.parent.mkdir(parents=True, exist_ok=True)
    with record.open("a", encoding="utf-8") as handle:
        handle.write(new_line(record) + json.dumps(line, sort_keys=True) + "\n")
    return record


class SdkRetirement:
    """:class:`RetirementPort` over a Databricks SDK ``WorkspaceClient``."""

    def __init__(self, client: Any) -> None:  # noqa: ANN401 - a WorkspaceClient or a fake
        """Wrap ``client``."""
        self.client = client
        self._spaces = SdkGenieQuality(client)
        self._reader = SdkAgentReader(client)

    def spaces(self) -> list[RemoteSpace]:
        """Return the deployed spaces."""
        return self._spaces.spaces()

    def read(self, space_id: str) -> dict[str, Any]:
        """Read the agent with its serialized body (needs CAN EDIT on it)."""
        return self._reader.read(space_id)

    def trash(self, space_id: str) -> None:
        """Move the agent to the trash."""
        self.client.genie.trash_space(space_id)


def connect(context: ExecutionContext) -> RetirementPort:
    """Build the SDK adapter for the context's explicit profile (never a fallback profile)."""
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integration loaded where used

    if context.profile is None:
        msg = "genie-retire needs an explicit Databricks profile: pass --profile"
        raise ConfigError(msg)
    return SdkRetirement(Clients(context).workspace())


__all__ = ["Plan", "RetirementPort", "SdkRetirement", "connect", "export", "plan_retirement", "resolve", "retire"]
