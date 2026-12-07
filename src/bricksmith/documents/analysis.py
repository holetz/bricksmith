"""Analysis records: a document's ``[analysis]`` front-matter table, its validation level and its cited tests.

The record states what the analysis is (``type``), where it stands (``state``), which data it used (``provenance``),
how far its result can be trusted (``level``, 1 to 4) and which named tests prove its examples (``tests``, each
``path::name``). Documents without the table are untouched. Checking a cited test reads committed history only.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from bricksmith.documents.model import Finding

if TYPE_CHECKING:
    from bricksmith.documents.citations import Git
    from bricksmith.documents.model import Document

STATES = ("draft", "running", "concluded", "archived")
LEVELS: dict[int, tuple[str, str]] = {
    1: ("exploratory", "state what was observed in the examined data"),
    2: ("reproduced", "assert the result for the examined data; it can be rerun from its provenance"),
    3: ("reviewed", "assert the result for the population in scope; someone other than the owner checked it"),
    4: ("verified", "rely on the result for a decision or publication; its examples are proven by cited tests"),
}
_REPRODUCED, _REVIEWED, _VERIFIED = 2, 3, 4
_TEST = re.compile(r"(?P<path>[^\s:@`]+)::(?P<classes>(?:[A-Za-z_]\w*::)*)(?P<name>[A-Za-z_]\w*)")
_TEST_FILE = re.compile(r"(?:test_\w*|\w*_test)\.py")


@dataclass(frozen=True)
class Record:
    """A parsed ``[analysis]`` table; ``level`` is 0 when it is missing or not an integer 1 to 4."""

    type: str
    state: str
    provenance: tuple[str, ...]
    level: int
    tests: tuple[str, ...]

    @property
    def level_name(self) -> str:
        """The level's name (empty for an invalid level)."""
        return LEVELS.get(self.level, ("", ""))[0]

    @property
    def allows(self) -> str:
        """What the level lets the analysis assert (empty for an invalid level)."""
        return LEVELS.get(self.level, ("", ""))[1]


def _texts(value: object) -> tuple[str, ...] | None:
    if not isinstance(value, list):
        return None
    items = tuple(v for v in value if isinstance(v, str) and v.strip())  # pyright: ignore[reportUnknownVariableType]
    return items if len(items) == len(value) else None  # pyright: ignore[reportUnknownArgumentType]


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def record(document: Document) -> Record | None:
    """Return the document's analysis record, or ``None`` when it has no ``[analysis]`` table."""
    table = document.meta.get("analysis")
    if not isinstance(table, dict):
        return None
    level = table.get("level")  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]
    return Record(
        type=_text(table.get("type")),  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        state=_text(table.get("state")),  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        provenance=_texts(table.get("provenance")) or (),  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        level=level if isinstance(level, int) and not isinstance(level, bool) and level in LEVELS else 0,
        tests=_texts(table.get("tests")) or (),  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    )


def parse_test(text: str) -> tuple[str, str] | None:
    """Return ``(path, name)`` of a test citation ``path::name`` (or ``path::Class::name``), else ``None``."""
    parts = _parts(text)
    return (parts[0], parts[2]) if parts else None


def _parts(text: str) -> tuple[str, tuple[str, ...], str] | None:
    """Return ``(path, classes, name)`` of a test citation, else ``None``."""
    match = _TEST.fullmatch(text.strip())
    if match is None:
        return None
    return match["path"], tuple(match["classes"].split("::")[:-1]), match["name"]


def _resolve(content: bytes, classes: tuple[str, ...], test: str) -> str | None:
    """Return why ``classes`` and ``test`` do not resolve to a function in the parsed file, else ``None``."""
    try:
        body = ast.parse(content).body
    except (SyntaxError, ValueError):
        return "does not parse"
    for name in classes:
        cls = next((n for n in body if isinstance(n, ast.ClassDef) and n.name == name), None)
        if cls is None:
            return f"defines no class {name}"
        body = cls.body
    if any(isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and n.name == test for n in body):
        return None
    return f"defines no test named {test}" + (f" in {'::'.join(classes)}" if classes else "")


def validate_record(document: Document) -> list[Finding]:
    """Return the findings of the record's own shape and of what its level requires (no git needed)."""
    table = document.meta.get("analysis")
    if table is None:
        return []
    name = document.path.as_posix()
    if not isinstance(table, dict):
        return [Finding(name, "analysis", "analysis", "analysis must be a table")]
    found = record(document)
    assert found is not None  # noqa: S101 - a dict table always parses
    findings: list[Finding] = []
    if not found.type:
        findings.append(Finding(name, "analysis-type", "analysis.type", "type must be a non-empty text"))
    if found.state not in STATES:
        findings.append(Finding(name, "analysis-state", "analysis.state", f"state must be one of {', '.join(STATES)}"))
    if found.level == 0:
        findings.append(Finding(name, "analysis-level", "analysis.level", "level must be an integer from 1 to 4"))
    findings.extend(
        Finding(name, f"analysis-{key}", f"analysis.{key}", f"{key} must be a list of texts")
        for key in ("provenance", "tests")
        if key in table and _texts(table[key]) is None  # pyright: ignore[reportUnknownArgumentType]
    )
    findings.extend(_minimums(name, found))
    return findings


def _minimums(name: str, found: Record) -> list[Finding]:
    """Return what each level needs: provenance from 2, a concluded state from 3, a cited test at 4."""
    needs = (
        (_REPRODUCED, bool(found.provenance), "analysis.provenance", "provenance"),
        (_REVIEWED, found.state in ("concluded", "archived"), "analysis.state", "state concluded or archived"),
        (_VERIFIED, bool(found.tests), "analysis.tests", "at least one cited test"),
    )
    return [
        Finding(name, "analysis-minimum", subject, f"level {found.level} needs {what}")
        for level, met, subject, what in needs
        if found.level >= level and not met
    ]


def check_tests(git: Git, document: Document, *, target: str) -> list[Finding]:
    """Return the findings of the cited tests: each a ``test*`` function, in its cited classes, in a test file."""
    found = record(document)
    if found is None:
        return []
    name = document.path.as_posix()
    findings: list[Finding] = []
    for cited in found.tests:
        parsed = _parts(cited)
        if parsed is None:
            message = "a test citation looks like path::name or path::Class::name"
            findings.append(Finding(name, "test-citation-syntax", cited, message))
            continue
        path, classes, test = parsed
        blob = git.blob(target, path)
        if blob is None:
            findings.append(Finding(name, "test-missing-file", cited, f"{path} does not exist at the checked revision"))
            continue
        if _TEST_FILE.fullmatch(path.rsplit("/", 1)[-1]) is None:
            message = f"{path} is not a test file (test_*.py or *_test.py)"
            findings.append(Finding(name, "test-not-a-test", cited, message))
            continue
        if not test.startswith("test"):
            findings.append(Finding(name, "test-not-a-test", cited, f"{test} is not a test function (test*)"))
            continue
        _, content = git.run("cat-file", "blob", blob)
        problem = _resolve(content, classes, test)
        if problem is not None:
            findings.append(Finding(name, "test-missing", cited, f"{path} {problem}"))
    return findings


def render(document: Document) -> str:
    """Return the document text with an analysis banner (type, state, level and what it allows) ahead of the body."""
    found = record(document)
    text = document.raw.decode("utf-8", "replace")
    if found is None:
        return text
    level = f"{found.level} ({found.level_name}): may {found.allows}" if found.level else "invalid"
    banner = [
        "> **Analysis record**",
        f"> - type: {found.type or '-'}; state: {found.state or '-'}",
        f"> - validation level: {level}",
        f"> - provenance: {'; '.join(found.provenance) or '-'}",
        f"> - cited tests: {', '.join(found.tests) or '-'}",
        "",
    ]
    return "\n".join(banner) + "\n" + document.body.lstrip("\n")
