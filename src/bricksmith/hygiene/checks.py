"""Repository hygiene rules over the files a project's git index tracks; stdlib only."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from bricksmith.errors import ConfigError

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

PROJECT_FILE = "bricksmith.toml"
DEFAULT_MAX_FILE_BYTES = 1_000_000
_KEYS = frozenset({"max_file_bytes", "folders"})

FILE_TOO_LARGE = "file_too_large"
NOTEBOOK_OUTPUTS = "notebook_outputs"
NOTEBOOK_UNREADABLE = "notebook_unreadable"
PATH_CHARACTERS = "path_characters"
IGNORED_TRACKED = "ignored_tracked"
UNDECLARED_FOLDER = "undeclared_folder"


@dataclass(frozen=True)
class HygieneConfig:
    """The size cap and the declared top-level folders."""

    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES
    folders: tuple[str, ...] = ()


@dataclass(frozen=True)
class Finding:
    """One violation: the rule, the path it concerns and why."""

    rule: str
    path: str
    message: str

    def to_dict(self) -> dict[str, str]:
        """Return the finding as a plain mapping."""
        return {"rule": self.rule, "path": self.path, "message": self.message}


@dataclass(frozen=True)
class HygieneReport:
    """The findings of one check and the configuration it ran under."""

    config: HygieneConfig
    files: int
    findings: tuple[Finding, ...] = field(default_factory=tuple)

    @property
    def ok(self) -> bool:
        """Tell whether the repository has no violation."""
        return not self.findings

    def to_dict(self) -> dict[str, object]:
        """Return the report as a JSON-ready mapping."""
        return {
            "ok": self.ok,
            "files": self.files,
            "max_file_bytes": self.config.max_file_bytes,
            "folders": list(self.config.folders),
            "findings": [finding.to_dict() for finding in self.findings],
        }

    def to_text(self) -> str:
        """Return a readable summary, one line per finding."""
        lines = [f"{finding.rule}: {finding.path} — {finding.message}" for finding in self.findings]
        verdict = "ok" if self.ok else f"{len(self.findings)} violation(s)"
        lines.append(f"hygiene: {self.files} tracked file(s), {verdict}")
        return "\n".join(lines)


def load_config(project: Path) -> HygieneConfig:
    """Read ``[hygiene]`` from ``project/bricksmith.toml``; a missing file or table yields the defaults."""
    path = project / PROJECT_FILE
    if not path.is_file():
        return HygieneConfig()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        msg = f"{path}: {error}"
        raise ConfigError(msg) from error
    return parse_config(data.get("hygiene", {}))


def parse_config(table: object) -> HygieneConfig:
    """Validate a ``[hygiene]`` table."""
    where = f"{PROJECT_FILE}: [hygiene]"
    if not isinstance(table, dict):
        msg = f"{where} must be a table"
        raise ConfigError(msg)
    unknown = sorted(set(table) - _KEYS)
    if unknown:
        msg = f"{where}: unknown keys {', '.join(unknown)}; expected {', '.join(sorted(_KEYS))}"
        raise ConfigError(msg)
    size = table.get("max_file_bytes", DEFAULT_MAX_FILE_BYTES)
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        msg = f"{where}: max_file_bytes must be a positive integer"
        raise ConfigError(msg)
    folders = table.get("folders", [])
    if not isinstance(folders, list) or not all(isinstance(item, str) and item for item in folders):
        msg = f"{where}: folders must be a list of folder names"
        raise ConfigError(msg)
    return HygieneConfig(max_file_bytes=size, folders=tuple(folders))


def _git(root: Path, *args: str) -> bytes:
    git = shutil.which("git")
    if git is None:
        msg = "git is not installed: the hygiene check reads the git index"
        raise ConfigError(msg)
    command = [git, "-c", "core.quotePath=false", *args]
    result = subprocess.run(command, cwd=root, capture_output=True, check=False)  # noqa: S603 - fixed git argv
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip()
        msg = f"{root} is not a git work tree: {detail}"
        raise ConfigError(msg)
    return result.stdout


def _require_top_level(root: Path) -> None:
    top = Path(os.fsdecode(_git(root, "rev-parse", "--show-toplevel").strip()))
    if top.resolve() != root.resolve():
        msg = f"{root} is not the root of a git work tree (the root is {top})"
        raise ConfigError(msg)


def _git_paths(root: Path, *args: str) -> list[str]:
    return [os.fsdecode(raw) for raw in _git(root, "ls-files", "-z", *args).split(b"\0") if raw]


def _printable(path: str) -> str:
    return path.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def _bad_characters(path: str) -> bool:
    return any(not char.isascii() or char.isspace() for char in path)


def _notebook(root: Path, path: str) -> Finding | None:
    try:
        document = json.loads((root / path).read_text(encoding="utf-8"))
        cells = document.get("cells", [])
        saved = isinstance(cells, list) and any(isinstance(cell, dict) and cell.get("outputs") for cell in cells)
    except (OSError, UnicodeDecodeError, ValueError, AttributeError):
        return Finding(NOTEBOOK_UNREADABLE, path, "not a readable notebook JSON document")
    if not isinstance(cells, list):
        return Finding(NOTEBOOK_UNREADABLE, path, "not a readable notebook JSON document")
    if saved:
        return Finding(NOTEBOOK_OUTPUTS, path, "cells carry saved outputs; clear them before committing")
    return None


def _file_findings(root: Path, path: str, config: HygieneConfig) -> Iterable[Finding]:
    shown = _printable(path)
    if _bad_characters(path):
        yield Finding(PATH_CHARACTERS, shown, "the path holds whitespace or non-ASCII characters")
    full = root / path
    if not full.is_file():
        return
    size = full.stat().st_size
    if size > config.max_file_bytes:
        yield Finding(FILE_TOO_LARGE, shown, f"{size} bytes exceeds the cap of {config.max_file_bytes}")
    if path.endswith(".ipynb"):
        finding = _notebook(root, path)
        if finding is not None:
            yield Finding(finding.rule, shown, finding.message)


def check_repository(project: str | Path, config: HygieneConfig | None = None) -> HygieneReport:
    """Check the files the git index of ``project`` tracks against the hygiene rules."""
    root = Path(project)
    config = config if config is not None else load_config(root)
    _require_top_level(root)
    tracked = _git_paths(root)
    findings: list[Finding] = []
    for path in tracked:
        findings.extend(_file_findings(root, path, config))
    ignored = _git_paths(root, "--cached", "--ignored", "--exclude-standard")
    reason = "tracked although the ignore rules match it"
    findings.extend(Finding(IGNORED_TRACKED, _printable(path), reason) for path in ignored)
    findings.extend(_folder_findings(tracked, config.folders))
    order = sorted(findings, key=lambda finding: (finding.rule, finding.path))
    return HygieneReport(config=config, files=len(tracked), findings=tuple(order))


def _folder_findings(tracked: Sequence[str], declared: Sequence[str]) -> Iterable[Finding]:
    folders = sorted({path.split("/", 1)[0] for path in tracked if "/" in path})
    for folder in folders:
        if folder not in declared:
            yield Finding(UNDECLARED_FOLDER, _printable(folder), "top-level folder not declared in [hygiene] folders")
