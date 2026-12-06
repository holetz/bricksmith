"""Versioned documents: TOML front matter between ``+++`` lines, validated into findings.

A document carries ``version``, ``status``, ``owner`` and ``sources`` (citations ``path@sha:lines``); an optional
``id`` names its published folder. Validation never raises on content: every problem is a ``Finding``.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

FENCE = "+++"
STATUSES = ("draft", "review", "issued", "superseded")
_VERSION = re.compile(r"\d+\.\d+(?:\.\d+)?")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]*")
CITATION = re.compile(r"(?P<path>[^\s@`]+)@(?P<sha>[0-9a-fA-F]{7,40}):(?P<start>\d+)(?:-(?P<end>\d+))?")
_INLINE = re.compile(r"`([^`\n]+)`")


@dataclass(frozen=True)
class Citation:
    """A pointer to lines ``start``..``end`` (1-based, inclusive) of ``path`` as it was at commit ``sha``."""

    path: str
    sha: str
    start: int
    end: int

    @classmethod
    def parse(cls, text: str) -> Citation | None:
        """Return the citation ``text`` spells, or ``None`` when it is not one."""
        match = CITATION.fullmatch(text.strip())
        if match is None:
            return None
        start = int(match["start"])
        return cls(match["path"], match["sha"].lower(), start, int(match["end"]) if match["end"] else start)

    def __str__(self) -> str:
        """Return the ``path@sha:lines`` form."""
        lines = str(self.start) if self.start == self.end else f"{self.start}-{self.end}"
        return f"{self.path}@{self.sha}:{lines}"


@dataclass(frozen=True)
class Finding:
    """One problem in one document: a stable ``code``, the field or citation it concerns and a message."""

    document: str
    code: str
    subject: str
    message: str


@dataclass(frozen=True)
class Document:
    """A parsed document: its path, raw bytes, front matter and the citations it carries."""

    path: Path
    raw: bytes
    meta: dict[str, object]
    body: str
    citations: tuple[Citation, ...] = ()
    findings: tuple[Finding, ...] = field(default=())

    @property
    def id(self) -> str:
        """The published folder name: the ``id`` key, else the file stem."""
        value = self.meta.get("id")
        return value if isinstance(value, str) and value else self.path.stem

    @property
    def version(self) -> str:
        """The ``version`` key as text (empty when absent)."""
        value = self.meta.get("version")
        return value if isinstance(value, str) else ""

    @property
    def status(self) -> str:
        """The ``status`` key as text (empty when absent)."""
        value = self.meta.get("status")
        return value if isinstance(value, str) else ""

    @property
    def owner(self) -> str:
        """The ``owner`` key as text (empty when absent)."""
        value = self.meta.get("owner")
        return value if isinstance(value, str) else ""

    @property
    def sources(self) -> tuple[str, ...]:
        """The ``sources`` entries that are strings."""
        value = self.meta.get("sources")
        return tuple(v for v in value if isinstance(v, str)) if isinstance(value, list) else ()


def has_front_matter(text: str) -> bool:
    """Whether ``text`` opens with a ``+++`` line."""
    return text.split("\n", 1)[0].rstrip("\r") == FENCE


def _split(text: str) -> tuple[str, str] | None:
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n") != FENCE:
        return None
    for index, line in enumerate(lines[1:], start=1):
        if line.rstrip("\r\n") == FENCE:
            return "".join(lines[1:index]), "".join(lines[index + 1 :])
    return None


def _validate_meta(name: str, meta: dict[str, object]) -> list[Finding]:
    findings: list[Finding] = []
    version = meta.get("version")
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        findings.append(Finding(name, "version", "version", "version must be text like 1.0 or 1.0.2"))
    status = meta.get("status")
    if status not in STATUSES:
        findings.append(Finding(name, "status", "status", f"status must be one of {', '.join(STATUSES)}"))
    owner = meta.get("owner")
    if not isinstance(owner, str) or not owner.strip():
        findings.append(Finding(name, "owner", "owner", "owner must be a non-empty text"))
    document_id = meta.get("id")
    if document_id is not None and (not isinstance(document_id, str) or not _ID.fullmatch(document_id)):
        findings.append(Finding(name, "id", "id", "id must be letters, digits, '_', '.' or '-'"))
    sources = meta.get("sources")
    if not isinstance(sources, list):
        findings.append(Finding(name, "sources", "sources", "sources must be a list of citations path@sha:lines"))
        return findings
    bad = [entry for entry in sources if not isinstance(entry, str) or Citation.parse(entry) is None]  # pyright: ignore[reportUnknownVariableType]
    message = "a source must look like path@sha:N or path@sha:N-M"
    findings.extend(Finding(name, "citation-syntax", str(entry), message) for entry in bad)  # pyright: ignore[reportUnknownArgumentType]
    if not sources and status in STATUSES and status != "draft":
        findings.append(Finding(name, "sources", "sources", "only a draft may have no sources"))
    return findings


def _citations(meta: dict[str, object], body: str) -> tuple[list[Citation], list[Finding]]:
    found: list[Citation] = []
    findings: list[Finding] = []
    sources = meta.get("sources")
    texts = [s for s in sources if isinstance(s, str)] if isinstance(sources, list) else []  # pyright: ignore[reportUnknownVariableType]
    texts += [span for span in _INLINE.findall(body) if "@" in span and CITATION.fullmatch(span.strip())]
    for text in texts:
        citation = Citation.parse(text)
        if citation is None:
            continue
        if citation.start < 1 or citation.end < citation.start:
            findings.append(Finding("", "line-range", text, "lines must be N or N-M with 1 <= N <= M"))
        elif citation not in found:
            found.append(citation)
    return found, findings


def parse_document(path: Path | str, *, name: str | None = None) -> Document:
    """Read and validate one document; content problems become findings, an unreadable file raises ``OSError``."""
    source = Path(path)
    label = name or source.as_posix()
    raw = source.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return Document(source, raw, {}, "", (), (Finding(label, "encoding", "file", "a document must be UTF-8"),))
    parts = _split(text)
    if parts is None:
        finding = Finding(label, "front-matter", "file", "a document opens with TOML front matter between +++ lines")
        return Document(source, raw, {}, text, (), (finding,))
    head, body = parts
    try:
        meta = tomllib.loads(head)
    except tomllib.TOMLDecodeError as error:
        finding = Finding(label, "front-matter", "file", f"front matter is not valid TOML: {error}")
        return Document(source, raw, {}, body, (), (finding,))
    citations, range_findings = _citations(meta, body)
    findings = _validate_meta(label, meta) + [Finding(label, f.code, f.subject, f.message) for f in range_findings]
    return Document(source, raw, meta, body, tuple(citations), tuple(findings))


def discover(paths: list[Path | str]) -> tuple[list[Path], list[Finding]]:
    """Expand files and directories: a named file is always a document; a directory yields its ``*.md`` with ``+++``."""
    found: list[Path] = []
    findings: list[Finding] = []
    for entry in map(Path, paths):
        if entry.is_dir():
            for candidate in sorted(entry.rglob("*.md")):
                try:
                    head = candidate.read_text(encoding="utf-8", errors="replace")[:8]
                except OSError:
                    continue
                if has_front_matter(head) and candidate not in found:
                    found.append(candidate)
        elif entry.is_file():
            if entry not in found:
                found.append(entry)
        else:
            findings.append(Finding(entry.as_posix(), "missing", "file", "no such file or directory"))
    return found, findings
