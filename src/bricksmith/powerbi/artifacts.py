"""Versioned report artifacts: each stored file is an immutable version with a manifest; a pointer names the newest.

The layout under ``root`` is::

    <root>/<name>/v1/<file>            the stored bytes
    <root>/<name>/v1/manifest.json     name, version, file, size, sha256, created, source
    <root>/<name>/LATEST               the newest version's directory name ("v1")

A version directory is created exclusively, so a rerun or a concurrent store never overwrites one; storing bytes
whose sha256 equals the newest version's returns that version instead of adding a copy. ``root`` is any filesystem
path: a local directory, or a ``/Volumes/...`` path where the code runs on Databricks.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bricksmith.errors import UsageError

if TYPE_CHECKING:
    from collections.abc import Callable

POINTER = "LATEST"
MANIFEST = "manifest.json"
_VERSION = re.compile(r"^v([1-9][0-9]*)$")
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_CHUNK = 1 << 20


@dataclass(frozen=True)
class Artifact:
    """One stored version of a report file."""

    name: str
    version: int
    file: str
    size: int
    sha256: str
    created: str
    source: str
    path: str

    def payload(self) -> dict[str, Any]:
        """Return the artifact as JSON-able fields."""
        return asdict(self)


def sha256_of(path: Path) -> str:
    """Return the hex sha256 of a file, read in chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _folder(root: Path, name: str) -> Path:
    if not _NAME.match(name):
        msg = f"artifact name {name!r}: use letters, digits, '.', '_' or '-', starting with a letter or digit"
        raise UsageError(msg)
    return Path(root) / name


def _numbers(folder: Path) -> list[int]:
    if not folder.is_dir():
        return []
    return sorted(int(m.group(1)) for item in folder.iterdir() if item.is_dir() and (m := _VERSION.match(item.name)))


def _read(folder: Path, version: int) -> Artifact:
    directory = folder / f"v{version}"
    try:
        data = json.loads((directory / MANIFEST).read_text(encoding="utf-8"))
        return Artifact(
            str(data["name"]),
            int(data["version"]),
            str(data["file"]),
            int(data["size"]),
            str(data["sha256"]),
            str(data["created"]),
            str(data.get("source", "")),
            str(directory / str(data["file"])),
        )
    except (OSError, ValueError, KeyError, TypeError) as error:
        msg = f"{directory / MANIFEST} is unreadable: {type(error).__name__}"
        raise UsageError(msg) from None


def versions(root: Path | str, name: str) -> list[Artifact]:
    """Return every stored version of ``name``, oldest first."""
    folder = _folder(Path(root), name)
    return [_read(folder, number) for number in _numbers(folder)]


def latest(root: Path | str, name: str) -> Artifact | None:
    """Return the version the pointer names, or ``None`` when nothing was stored."""
    folder = _folder(Path(root), name)
    pointer = folder / POINTER
    if not pointer.is_file():
        return None
    match = _VERSION.match(pointer.read_text(encoding="utf-8").strip())
    if not match:
        msg = f"{pointer} does not name a version"
        raise UsageError(msg)
    return _read(folder, int(match.group(1)))


def next_version(root: Path | str, name: str, file: Path | str) -> tuple[int, bool]:
    """Return ``(version, reused)``: the version storing ``file`` would yield and whether it is the newest one."""
    current = latest(root, name)
    if current is not None and current.sha256 == sha256_of(Path(file)):
        return current.version, True
    numbers = _numbers(_folder(Path(root), name))
    return (numbers[-1] + 1 if numbers else 1), False


def store(
    root: Path | str,
    name: str,
    file: Path | str,
    *,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> tuple[Artifact, bool]:
    """Store ``file`` as the next version of ``name``; return it and whether an identical newest one was reused."""
    source = Path(file)
    if not source.is_file():
        msg = f"{source}: not a file"
        raise UsageError(msg)
    if source.name in (MANIFEST, POINTER):
        msg = f"{source}: a source named {source.name!r} collides with the store's own file; rename it before storing"
        raise UsageError(msg)
    folder = _folder(Path(root), name)
    version, reused = next_version(root, name, source)
    if reused:
        return _read(folder, version), True
    digest = sha256_of(source)
    folder.mkdir(parents=True, exist_ok=True)
    directory = folder / f"v{version}"
    try:
        directory.mkdir()
    except FileExistsError:
        msg = f"{directory} already exists; a stored version is never overwritten"
        raise UsageError(msg) from None
    target = directory / source.name
    shutil.copyfile(source, target)
    if sha256_of(target) != digest:
        msg = f"{target} does not match the source after the copy"
        raise UsageError(msg)
    manifest = {
        "name": name,
        "version": version,
        "file": source.name,
        "size": target.stat().st_size,
        "sha256": digest,
        "created": now().isoformat(timespec="seconds"),
        "source": str(source),
    }
    (directory / MANIFEST).write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary = folder / f".{POINTER}.{os.getpid()}"
    temporary.write_text(f"v{version}\n", encoding="utf-8")
    temporary.replace(folder / POINTER)
    return _read(folder, version), False


__all__ = ["MANIFEST", "POINTER", "Artifact", "latest", "next_version", "sha256_of", "store", "versions"]
