"""Turn triaged Genie feedback into proposed changes to the agent declaration, and age the thumbs-down backlog.

A reviewer's triage (the portal's log, or the ``feedback`` usage table where every log is shared) may carry the
corrected SQL of a question and one instruction line. :func:`propose` turns the latest ``fix`` triage of each message
into proposals: a :class:`~bricksmith.dab.genie.Benchmark` from the corrected SQL, an
:class:`~bricksmith.dab.genie.ExampleSql` too when the class says the agent picked the wrong source, grain, filter or
join, and an appended instruction line. :func:`apply_to_file` writes them into the declaration file by inserting at
the parsed positions, then imports the edited text and refuses unless it declares exactly the expected agent.
:func:`thumbs_down_backlog` counts the negative ratings nobody triaged, per agent, with their age.

Standard library only; no workspace call.
"""

from __future__ import annotations

import ast
import dataclasses
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from bricksmith.dab.genie import Benchmark, ExampleSql, GenieSpaceSpec, load_specs
from bricksmith.dab.genie_import import _literal
from bricksmith.dab.jobs import Findings
from bricksmith.errors import ValidationError

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

#: Classes whose corrected SQL also teaches the agent by example: it picked the wrong source, grain, filter or join.
EXAMPLE_CLASSES: Final = frozenset({"source-field", "grain-measure", "filter-value", "join"})
#: Classes no declaration change fixes.
NO_FIX_CLASSES: Final = frozenset({"out-of-scope", "missing-data", "ground-truth"})
#: The declaration field each proposal kind appends to.
FIELDS: Final = {"benchmark": "benchmarks", "example": "examples", "instruction": "instructions"}
_DAY = 86_400.0


@dataclass(frozen=True)
class Triage:
    """One triage of a message, from either source shape."""

    space: str
    message: str
    cls: str
    decision: str
    question: str = ""
    sql: str = ""
    instruction: str = ""
    at: datetime | None = None


@dataclass(frozen=True)
class Proposal:
    """One proposed change: ``kind`` is ``benchmark``, ``example`` or ``instruction``; ``value`` the item appended."""

    kind: str
    message: str
    cls: str
    value: Benchmark | ExampleSql | str

    def python(self) -> str:
        """Return the Python the change adds to the declaration."""
        return _literal(self.value, 0, set())

    def to_dict(self) -> dict[str, Any]:
        """Return the proposal as JSON-able fields."""
        value = self.value if isinstance(self.value, str) else dataclasses.asdict(self.value)
        return {"kind": self.kind, "field": FIELDS[self.kind], "message": self.message, "class": self.cls,
                "value": value, "python": self.python()}  # fmt: skip


@dataclass(frozen=True)
class Skipped:
    """A triaged message that yields no proposal, and why."""

    message: str
    reason: str

    def to_dict(self) -> dict[str, str]:
        """Return the skip as JSON-able fields."""
        return {"message": self.message, "reason": self.reason}


@dataclass(frozen=True)
class Proposals:
    """What one agent's triage proposes."""

    key: str
    space_id: str
    proposals: tuple[Proposal, ...]
    skipped: tuple[Skipped, ...]

    def to_dict(self) -> dict[str, Any]:
        """Return the proposals as JSON-able fields."""
        return {"agent": self.key, "space_id": self.space_id, "proposals": [p.to_dict() for p in self.proposals],
                "skipped": [s.to_dict() for s in self.skipped]}  # fmt: skip

    def to_text(self) -> str:
        """Return a readable preview: each proposal with the Python it adds, then the skipped messages."""
        lines = [f"genie agent {self.key} ({self.space_id}): {len(self.proposals)} proposal(s)"]
        for item in self.proposals:
            lines.append(f"+ {FIELDS[item.kind]} (message {item.message}, {item.cls}):")
            lines.extend(f"    {line}" for line in item.python().splitlines())
        lines.extend(f"- skipped message {item.message}: {item.reason}" for item in self.skipped)
        return "\n".join(lines)


def _text(value: object) -> str:
    return "" if value is None else str(value).strip()


def _when(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    text = _text(value)
    if not text:
        return None
    try:
        found = datetime.fromisoformat(text)
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def read_triage(rows: Iterable[Mapping[str, Any]]) -> list[Triage]:
    """Normalize triage-log rows and ``feedback`` table rows (only ``source = 'triage'``) into :class:`Triage`."""
    found: list[Triage] = []
    for row in rows:
        if "space_id" in row or "triage_class" in row:
            if _text(row.get("source")) != "triage":
                continue
            values = (row.get("space_id"), row.get("message_id"), row.get("triage_class"), row.get("corrected_sql"),
                      row.get("recorded_at"))  # fmt: skip
        else:
            values = (row.get("space"), row.get("message"), row.get("class"), row.get("sql"), row.get("at"))
        space, message, cls, sql, at = values
        texts = (_text(space), _text(message), _text(cls), _text(row.get("decision")), _text(row.get("question")))
        found.append(Triage(*texts, sql=_text(sql), instruction=_text(row.get("instruction")), at=_when(at)))
    return found


def latest_triage(rows: Iterable[Triage]) -> dict[tuple[str, str], Triage]:
    """Return the newest triage of each ``(space, message)``; rows without a time keep their order."""
    ordered = sorted(enumerate(rows), key=lambda item: (item[1].at or datetime.min.replace(tzinfo=UTC), item[0]))
    return {(row.space, row.message): row for _, row in ordered}


def _norm(text: str) -> str:
    return " ".join(text.split()).casefold()


def _from_sql(row: Triage, benchmarked: set[str], examples: set[str], skipped: list[Skipped]) -> list[Proposal]:
    """Return the benchmark and example a corrected SQL proposes, recording why one is skipped."""
    if not row.question:
        skipped.append(Skipped(row.message, "the corrected SQL has no question"))
        return []
    found: list[Proposal] = []
    key = _norm(row.question)
    if key in benchmarked:
        skipped.append(Skipped(row.message, "the question is already a benchmark"))
    else:
        benchmarked.add(key)
        found.append(Proposal("benchmark", row.message, row.cls, Benchmark(row.question, row.sql)))
    if row.cls in EXAMPLE_CLASSES and key not in examples:
        examples.add(key)
        found.append(Proposal("example", row.message, row.cls, ExampleSql(row.question, row.sql)))
    return found


def propose(spec: GenieSpaceSpec, rows: Iterable[Mapping[str, Any]], space_id: str) -> Proposals:
    """Return the proposals the latest ``fix`` triage of each message of ``space_id`` makes for ``spec``.

    A question already benchmarked (or already an example) and an instruction line already declared are skipped as
    duplicates, so running twice over the same triage proposes nothing new.
    """
    benchmarked = {_norm(item.question) for item in spec.benchmarks}
    examples = {_norm(item.question) for item in spec.examples}
    lines = {_norm(line) for line in spec.instructions}
    proposals: list[Proposal] = []
    skipped: list[Skipped] = []
    for (space, message), row in latest_triage(read_triage(rows)).items():
        if space != space_id or row.decision != "fix":
            continue
        if row.cls in NO_FIX_CLASSES:
            skipped.append(Skipped(message, f"class {row.cls} is not fixed in the declaration"))
            continue
        if row.sql:
            proposals.extend(_from_sql(row, benchmarked, examples, skipped))
        if row.instruction:
            if _norm(row.instruction) in lines:
                skipped.append(Skipped(message, "the instruction line is already declared"))
            else:
                lines.add(_norm(row.instruction))
                proposals.append(Proposal("instruction", message, row.cls, row.instruction))
        if not row.sql and not row.instruction:
            skipped.append(Skipped(message, "the triage carries no corrected SQL and no instruction line"))
    return Proposals(spec.key, space_id, tuple(proposals), tuple(skipped))


def expected_spec(spec: GenieSpaceSpec, proposals: Sequence[Proposal]) -> GenieSpaceSpec:
    """Return ``spec`` with every proposal appended to its field."""
    added: dict[str, tuple[Any, ...]] = dict.fromkeys(FIELDS.values(), ())
    for item in proposals:
        added[FIELDS[item.kind]] += (item.value,)
    return dataclasses.replace(spec, **{name: getattr(spec, name) + items for name, items in added.items() if items})


# -- the declaration source --------------------------------------------------------------------------------------------


def find_declaration(root: Path, files: Sequence[str], key: str) -> tuple[str, GenieSpaceSpec]:
    """Return the declared file (project-relative) that defines the agent ``key``, and its spec."""
    for name in files:
        findings = Findings()
        for spec in load_specs(root, [name], findings):
            if spec.key == key:
                return name, spec
    msg = f"no file under [bundle] genie_spaces declares the Genie agent {key!r}"
    raise ValidationError(msg)


def _is_spec_call(node: ast.AST, key: str) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
    if name != "GenieSpaceSpec":
        return False
    for keyword in node.keywords:
        if keyword.arg == "key" and isinstance(keyword.value, ast.Constant):
            return keyword.value.value == key
    return bool(node.args) and isinstance(node.args[0], ast.Constant) and node.args[0].value == key


class _Source:
    """The declaration text as bytes, because ``ast`` column offsets count UTF-8 bytes."""

    def __init__(self, text: str) -> None:
        self.data = text.encode("utf-8")
        self.starts = [0]
        for index, byte in enumerate(self.data):
            if byte == ord("\n"):
                self.starts.append(index + 1)

    def offset(self, line: int, column: int) -> int:
        return self.starts[line - 1] + column

    def end(self, node: ast.AST) -> int:
        return self.offset(node.end_lineno or node.lineno, node.end_col_offset or 0)  # type: ignore[attr-defined]

    def indent(self, line: int) -> int:
        """Return the leading spaces of ``line``."""
        start = self.starts[line - 1]
        end = self.starts[line] if line < len(self.starts) else len(self.data)
        text = self.data[start:end]
        return len(text) - len(text.lstrip(b" "))

    def column(self, node: ast.AST, fallback: ast.AST) -> int:
        """Return where an item after ``node`` starts: its column when it opens its line, else one level in."""
        line, column = node.lineno, node.col_offset  # type: ignore[attr-defined]
        if self.indent(line) == column:
            return column
        return self.indent(fallback.lineno) + 4  # type: ignore[attr-defined]


def _after_last(source: _Source, last: ast.AST, close: int) -> tuple[int, str]:
    """Return where to insert after ``last`` (before ``close``) and the separator a new item needs first."""
    position = source.end(last)
    between = source.data[position:close]
    comma = between.find(b",")
    if comma >= 0 and not between[:comma].strip():
        return position + comma + 1, ""
    return position, ","


def _insertion(source: _Source, call: ast.Call, field: str, items: Sequence[Any], names: set[str]) -> tuple[int, str]:
    """Return ``(offset, text)`` appending ``items`` to ``field`` of the call (adding the keyword when absent)."""
    keyword = next((k for k in call.keywords if k.arg == field), None)
    if keyword is None:
        anchors = [*call.args, *call.keywords]
        indent = source.column(anchors[-1], call) if anchors else source.indent(call.lineno) + 4
        depth = indent // 4
        body = "".join(f"{' ' * (indent + 4)}{_literal(item, depth + 1, names)},\n" for item in items)
        value = f"{field}=(\n{body}{' ' * indent})"
        if not anchors:
            return source.end(call) - 1, f"\n{' ' * indent}{value},\n{' ' * (indent - 4)}"
        position, separator = _after_last(source, anchors[-1], source.end(call) - 1)
        return position, f"{separator}\n{' ' * indent}{value},"
    value = keyword.value
    if not isinstance(value, ast.Tuple) or source.data[source.end(value) - 1 : source.end(value)] != b")":
        msg = f"{field}= is not a tuple literal; add the proposals by hand"
        raise ValidationError(msg)
    close = source.end(value) - 1
    if value.elts:
        indent = source.column(value.elts[-1], keyword)
        position, separator = _after_last(source, value.elts[-1], close)
        text = "".join(f"\n{' ' * indent}{_literal(item, indent // 4, names)}," for item in items)
        return position, separator + text
    indent = source.indent(keyword.lineno) + 4
    body = "".join(f"\n{' ' * indent}{_literal(item, indent // 4, names)}," for item in items)
    return close, f"{body}\n{' ' * (indent - 4)}"


def _import_line(tree: ast.Module, source: _Source, missing: Sequence[str]) -> tuple[int, str]:
    imports = [node for node in tree.body if isinstance(node, ast.Import | ast.ImportFrom)]
    text = f"from bricksmith.dab.genie import {', '.join(missing)}\n"
    if imports:
        return source.offset((imports[-1].end_lineno or imports[-1].lineno) + 1, 0), text
    first = tree.body[0] if tree.body else None
    docstring = isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
    if docstring and first is not None:
        return source.offset((first.end_lineno or first.lineno) + 1, 0), text
    return 0, text


def edit_declaration(text: str, key: str, proposals: Sequence[Proposal]) -> str:
    """Return ``text`` with every proposal appended inside the module-level ``GenieSpaceSpec`` call of ``key``."""
    tree = ast.parse(text)
    calls = [node.value for node in tree.body
             if isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None
             and _is_spec_call(node.value, key)]  # fmt: skip
    if len(calls) != 1:
        msg = f"the declaration of {key!r} is not one module-level GenieSpaceSpec(...) call; add the proposals by hand"
        raise ValidationError(msg)
    call = calls[0]
    assert isinstance(call, ast.Call)  # noqa: S101 - narrowed by _is_spec_call
    source = _Source(text)
    names: set[str] = set()
    edits: list[tuple[int, str]] = []
    for kind, field in FIELDS.items():
        items = [item.value for item in proposals if item.kind == kind]
        if items:
            edits.append(_insertion(source, call, field, items, names))
    bound = {alias.asname or alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
             for alias in node.names}  # fmt: skip
    missing = sorted(names - bound)
    if missing:
        edits.append(_import_line(tree, source, missing))
    data = source.data
    for position, insert in sorted(edits, key=lambda edit: edit[0], reverse=True):
        data = data[:position] + insert.encode("utf-8") + data[position:]
    return data.decode("utf-8")


def apply_to_file(path: Path, spec: GenieSpaceSpec, proposals: Sequence[Proposal]) -> str:
    """Write the proposals into the declaration at ``path`` and return the new text.

    The edited text is imported from a temporary copy first; unless it declares exactly ``spec`` with the proposals
    appended, nothing is written and :class:`~bricksmith.errors.ValidationError` names the cause.
    """
    text = edit_declaration(path.read_text(encoding="utf-8"), spec.key, proposals)
    with tempfile.TemporaryDirectory() as folder:
        copy = Path(folder) / path.name
        copy.write_text(text, encoding="utf-8")
        findings = Findings()
        loaded = [item for item in load_specs(folder, [path.name], findings) if item.key == spec.key]
    if findings.items or loaded != [expected_spec(spec, proposals)]:
        detail = "; ".join(item.text() for item in findings.items) or "the edited file declares a different agent"
        msg = f"the proposals cannot be written to {path.name}: {detail}; add them by hand"
        raise ValidationError(msg)
    path.write_text(text, encoding="utf-8")
    return text


# -- the thumbs-down backlog ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Backlog:
    """The negative ratings of one agent nobody triaged: how many, the oldest age and how many exceed the limit."""

    space_id: str
    open: int
    oldest_days: float | None
    over_limit: int

    def to_dict(self) -> dict[str, Any]:
        """Return the backlog as JSON-able fields."""
        return dataclasses.asdict(self)


def thumbs_down_backlog(
    messages: Iterable[Mapping[str, Any]], triage: Iterable[Mapping[str, Any]], *, now: datetime,
    max_age_days: float | None = None,
) -> list[Backlog]:  # fmt: skip
    """Return, per agent (``space_id``), the negative-rated messages nobody triaged.

    Each entry carries how many are open, the oldest age in days and how many are older than ``max_age_days`` (the
    service level; ``None`` counts none).
    """
    triaged = {(row.space, row.message) for row in read_triage(triage)}
    ages: dict[str, list[float | None]] = {}
    for row in messages:
        space, message = _text(row.get("space_id")), _text(row.get("message_id"))
        if not space or _text(row.get("rating")).lower() != "negative" or (space, message) in triaged:
            continue
        created = _when(row.get("created_at"))
        ages.setdefault(space, []).append(None if created is None else (now - created).total_seconds() / _DAY)
    found: list[Backlog] = []
    for space, values in sorted(ages.items()):
        known = [value for value in values if value is not None]
        oldest = round(max(known), 1) if known else None
        over = sum(value > max_age_days for value in known) if max_age_days is not None else 0
        found.append(Backlog(space, len(values), oldest, over))
    return found


__all__ = [
    "EXAMPLE_CLASSES",
    "FIELDS",
    "NO_FIX_CLASSES",
    "Backlog",
    "Proposal",
    "Proposals",
    "Skipped",
    "Triage",
    "apply_to_file",
    "edit_declaration",
    "expected_spec",
    "find_declaration",
    "latest_triage",
    "propose",
    "read_triage",
    "thumbs_down_backlog",
]
