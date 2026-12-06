"""Workspace code backup: walk configured workspace folders, keep code files and write one dated archive per folder.

Each folder becomes ``<volume>/[<prefix>/]<YYYY-MM-DD>/<folder>.tgz``. Only files whose extension is on the
allow-list and whose size stays under the cap are kept; hidden entries (a name starting with ``.``, ``.git``
included) are skipped and Databricks Git folders are skipped unless opted in. ``plan_backup`` lists and selects
without reading content or writing anything; ``run_backup`` exports, archives and uploads.
"""

from __future__ import annotations

import io
import re
import tarfile
import tempfile
import tomllib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, Protocol, cast

from bricksmith.io.errors import PathError
from bricksmith.io.volumes import ArtifactStore, VolumeRef, validate_relative
from bricksmith.ops.errors import OpsConfigError

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from bricksmith.io.volumes import VolumeClient

PROJECT_FILE = "bricksmith.toml"
DEFAULT_EXTENSIONS: frozenset[str] = frozenset(
    {".py", ".sql", ".scala", ".r", ".ipynb", ".json", ".yaml", ".yml", ".toml", ".md", ".txt", ".sh", ".cfg", ".ini"}
)
DEFAULT_MAX_FILE_BYTES = 5 * 1024 * 1024
NOTEBOOK_EXTENSIONS: Mapping[str, str] = {"PYTHON": ".py", "SQL": ".sql", "SCALA": ".scala", "R": ".r"}
_UNSAFE = re.compile(r"[^A-Za-z0-9_.\-=@+]")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


@dataclass(frozen=True)
class WorkspaceObject:
    """One workspace entry: absolute path, object type (``DIRECTORY``, ``FILE``, ``NOTEBOOK``, ``REPO``, ...)."""

    path: str
    object_type: str
    language: str | None = None
    size: int | None = None
    modified_at: int | None = None  # epoch milliseconds

    @property
    def name(self) -> str:
        """Return the last path segment."""
        return self.path.rstrip("/").rsplit("/", 1)[-1]


class WorkspaceSource(Protocol):
    """Read access to workspace objects."""

    def list(self, path: str) -> list[WorkspaceObject]:
        """Return the direct children of the directory ``path``."""
        ...

    def export(self, obj: WorkspaceObject, max_bytes: int) -> bytes:
        """Return the source bytes of a file or notebook, at most ``max_bytes + 1`` of them."""
        ...


def _enum_value(value: Any) -> str | None:  # noqa: ANN401 - SDK enums or plain strings
    if value is None:
        return None
    return str(getattr(value, "value", value))


class SdkWorkspaceSource:
    """``WorkspaceSource`` over a Databricks ``WorkspaceClient`` (non-recursive list, source export)."""

    def __init__(self, workspace: Any) -> None:  # noqa: ANN401 - a WorkspaceClient
        """Keep the client."""
        self._workspace = workspace

    def list(self, path: str) -> list[WorkspaceObject]:
        """List the direct children of ``path``."""
        return [
            WorkspaceObject(
                path=str(item.path),
                object_type=_enum_value(item.object_type) or "",
                language=_enum_value(getattr(item, "language", None)),
                size=getattr(item, "size", None),
                modified_at=getattr(item, "modified_at", None),
            )
            for item in self._workspace.workspace.list(path)
        ]

    def export(self, obj: WorkspaceObject, max_bytes: int) -> bytes:
        """Download the object as source, reading at most ``max_bytes + 1`` bytes."""
        body: BinaryIO = self._workspace.workspace.download(obj.path)
        try:
            return body.read(max_bytes + 1)
        finally:
            body.close()


@dataclass(frozen=True)
class BackupConfig:
    """What to back up and where."""

    folders: tuple[str, ...]
    volume: str
    prefix: str = ""
    extensions: frozenset[str] = DEFAULT_EXTENSIONS
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES
    include_git_folders: bool = False

    def __post_init__(self) -> None:
        """Validate the configuration before anything is listed."""
        if not self.folders:
            msg = "nothing to back up: declare at least one workspace folder"
            raise OpsConfigError(msg)
        for folder in self.folders:
            if not folder.startswith("/") or folder.rstrip("/") == "":
                msg = f"workspace folder {folder!r} must be an absolute path below the workspace root"
                raise OpsConfigError(msg)
        try:
            VolumeRef.parse(self.volume)
            if self.prefix:
                validate_relative(self.prefix)
        except PathError as error:
            raise OpsConfigError(error.message) from None
        if self.max_file_bytes < 1:
            msg = "max_file_bytes must be a positive integer"
            raise OpsConfigError(msg)
        for ext in self.extensions:
            if not ext.startswith(".") or len(ext) < 2:  # noqa: PLR2004 - a dot and at least one character
                msg = f"extension {ext!r} must look like '.py'"
                raise OpsConfigError(msg)
        names = [archive_name(folder) for folder in self.folders]
        duplicates = sorted({name for name in names if names.count(name) > 1})
        if duplicates:
            msg = f"two folders map to the same archive name: {', '.join(duplicates)}"
            raise OpsConfigError(msg)


def archive_name(folder: str) -> str:
    """Return the archive base name of a folder: its last segment with unsafe characters replaced."""
    last = folder.rstrip("/").rsplit("/", 1)[-1]
    name = _UNSAFE.sub("_", last).strip(".")
    return name or "_"


def normalize_extension(text: str) -> str:
    """Return ``text`` as a lowercase extension with a leading dot."""
    text = text.strip().lower()
    return text if text.startswith(".") else f".{text}"


@dataclass(frozen=True)
class Skipped:
    """An entry left out; ``reason`` is ``hidden``, ``git-folder``, ``extension``, ``too-large`` or ``unsupported``."""

    path: str
    reason: str

    def to_dict(self) -> dict[str, str]:
        """Return the serializable form."""
        return {"path": self.path, "reason": self.reason}


@dataclass(frozen=True)
class Selected:
    """A file or notebook to archive under ``member`` (relative to the folder)."""

    obj: WorkspaceObject
    member: str


@dataclass
class FolderBackup:
    """The selection and, after ``run_backup``, the written archive of one folder."""

    folder: str
    archive: str
    selected: list[Selected] = field(default_factory=list[Selected])
    skipped: list[Skipped] = field(default_factory=list[Skipped])
    written: str | None = None
    size: int | None = None
    sha256: str | None = None

    @property
    def state(self) -> str:
        """Return ``empty``, ``planned`` or ``written``."""
        if self.written:
            return "written"
        return "planned" if self.selected else "empty"

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "archive": self.archive,
            "files": [item.member for item in self.selected],
            "folder": self.folder,
            "sha256": self.sha256,
            "size": self.size,
            "skipped": [item.to_dict() for item in self.skipped],
            "state": self.state,
            "written": self.written,
        }


@dataclass
class BackupReport:
    """What a backup selected, skipped and wrote."""

    volume: str
    date: str
    applied: bool
    folders: list[FolderBackup]

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "applied": self.applied,
            "date": self.date,
            "folders": [folder.to_dict() for folder in self.folders],
            "volume": self.volume,
        }

    def to_text(self) -> str:
        """Return a readable summary."""
        mode = "written" if self.applied else "preview (pass --apply to write)"
        lines = [f"code backup to {self.volume} for {self.date}: {mode}"]
        for folder in self.folders:
            lines.append(f"- {folder.folder} -> {folder.archive}: {len(folder.selected)} file(s), {folder.state}")
            if folder.written:
                lines.append(f"    {folder.size} bytes, sha256 {folder.sha256}")
            reasons: dict[str, int] = {}
            for item in folder.skipped:
                reasons[item.reason] = reasons.get(item.reason, 0) + 1
            if reasons:
                lines.append("    skipped: " + ", ".join(f"{n} {reason}" for reason, n in sorted(reasons.items())))
        return "\n".join(lines)


def _today() -> str:
    return datetime.now(UTC).date().isoformat()


def _relative(root: str, path: str) -> str:
    return path[len(root.rstrip("/")) :].lstrip("/")


def _walk(source: WorkspaceSource, config: BackupConfig, folder: str, backup: FolderBackup) -> None:
    root = folder.rstrip("/")
    try:
        children = source.list(root)
    except Exception as error:  # noqa: BLE001 - any client failure means the folder cannot be backed up
        msg = f"workspace folder {root} cannot be listed: {error}"
        raise OpsConfigError(msg) from None
    pending: list[str] = []
    while True:
        for obj in sorted(children, key=lambda item: item.path):
            kind = obj.object_type.upper()
            if obj.name.startswith("."):
                backup.skipped.append(Skipped(obj.path, "hidden"))
            elif kind == "DIRECTORY":
                pending.append(obj.path)
            elif kind == "REPO":
                if config.include_git_folders:
                    pending.append(obj.path)
                else:
                    backup.skipped.append(Skipped(obj.path, "git-folder"))
            elif kind in {"FILE", "NOTEBOOK"}:
                _select(config, root, obj, backup)
            else:
                backup.skipped.append(Skipped(obj.path, "unsupported"))
        if not pending:
            break
        children = source.list(pending.pop())
    backup.selected.sort(key=lambda item: item.member)


def _select(config: BackupConfig, root: str, obj: WorkspaceObject, backup: FolderBackup) -> None:
    member = _relative(root, obj.path)
    if obj.object_type.upper() == "NOTEBOOK":
        ext = NOTEBOOK_EXTENSIONS.get((obj.language or "").upper())
        if ext is None:
            backup.skipped.append(Skipped(obj.path, "unsupported"))
            return
        member += ext
    else:
        ext = Path(obj.name).suffix.lower()
    if ext not in config.extensions:
        backup.skipped.append(Skipped(obj.path, "extension"))
    elif obj.size is not None and obj.size > config.max_file_bytes:
        backup.skipped.append(Skipped(obj.path, "too-large"))
    else:
        backup.selected.append(Selected(obj, member))


def plan_backup(source: WorkspaceSource, config: BackupConfig, *, date: str | None = None) -> BackupReport:
    """List and select every folder without reading content or writing; a missing folder raises."""
    day = date or _today()
    if not _DATE.fullmatch(day):
        msg = f"backup date {day!r} must look like YYYY-MM-DD"
        raise OpsConfigError(msg)
    folders = []
    for folder in config.folders:
        backup = FolderBackup(folder.rstrip("/"), archive_path(config, day, folder))
        _walk(source, config, folder, backup)
        folders.append(backup)
    return BackupReport(config.volume, day, applied=False, folders=folders)


def archive_path(config: BackupConfig, date: str, folder: str) -> str:
    """Return the archive path relative to the volume: ``[<prefix>/]<date>/<folder>.tgz``."""
    parts = [config.prefix.strip("/")] if config.prefix else []
    return "/".join([*parts, date, f"{archive_name(folder)}.tgz"])


def _pack(source: WorkspaceSource, config: BackupConfig, backup: FolderBackup, target: Path) -> None:
    prefix = archive_name(backup.folder)
    kept: list[Selected] = []
    with tarfile.open(target, "w:gz") as archive:
        for item in backup.selected:
            data = source.export(item.obj, config.max_file_bytes)
            if len(data) > config.max_file_bytes:
                backup.skipped.append(Skipped(item.obj.path, "too-large"))
                continue
            info = tarfile.TarInfo(f"{prefix}/{item.member}")
            info.size = len(data)
            info.mtime = (item.obj.modified_at or 0) // 1000
            info.mode = 0o644
            archive.addfile(info, io.BytesIO(data))
            kept.append(item)
    backup.selected = kept


def run_backup(
    source: WorkspaceSource, client: VolumeClient, config: BackupConfig, *, date: str | None = None
) -> BackupReport:
    """Select, export, archive and upload every folder; nothing is written when a folder cannot be listed."""
    report = plan_backup(source, config, date=date)
    store = ArtifactStore(config.volume, client)
    with tempfile.TemporaryDirectory(prefix="bricksmith-backup-") as scratch:
        for backup in report.folders:
            if not backup.selected:
                continue
            local = Path(scratch) / f"{archive_name(backup.folder)}.tgz"
            _pack(source, config, backup, local)
            if not backup.selected:
                continue
            transfer = store.upload_file(backup.archive, local)
            backup.written, backup.size, backup.sha256 = transfer.path, transfer.size, transfer.sha256
    report.applied = True
    return report


def _strings(value: object, where: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):  # pyright: ignore[reportUnknownVariableType]
        msg = f"{PROJECT_FILE}: {where} must be a list of strings"
        raise OpsConfigError(msg)
    return list(value)  # pyright: ignore[reportUnknownArgumentType]


def parse_backup_table(table: Mapping[str, object]) -> dict[str, object]:
    """Validate the ``[ops.backup]`` table and return its settings as ``BackupConfig`` keyword arguments."""
    known = {"folders", "volume", "prefix", "extensions", "max_file_bytes", "include_git_folders"}
    unknown = sorted(set(table) - known)
    if unknown:
        msg = f"{PROJECT_FILE}: unknown [ops.backup] key(s): {', '.join(unknown)}"
        raise OpsConfigError(msg)
    out: dict[str, object] = {}
    if "folders" in table:
        out["folders"] = tuple(_strings(table["folders"], "[ops.backup] folders"))
    for key in ("volume", "prefix"):
        if key in table:
            if not isinstance(table[key], str):
                msg = f"{PROJECT_FILE}: [ops.backup] {key} must be a string"
                raise OpsConfigError(msg)
            out[key] = table[key]
    if "extensions" in table:
        values = _strings(table["extensions"], "[ops.backup] extensions")
        out["extensions"] = frozenset(normalize_extension(item) for item in values)
    out.update(_scalars(table))
    return out


def _scalars(table: Mapping[str, object]) -> dict[str, object]:
    out: dict[str, object] = {}
    if "max_file_bytes" in table:
        size = table["max_file_bytes"]
        if not isinstance(size, int) or isinstance(size, bool) or size < 1:
            msg = f"{PROJECT_FILE}: [ops.backup] max_file_bytes must be a positive integer"
            raise OpsConfigError(msg)
        out["max_file_bytes"] = size
    if "include_git_folders" in table:
        flag = table["include_git_folders"]
        if not isinstance(flag, bool):
            msg = f"{PROJECT_FILE}: [ops.backup] include_git_folders must be true or false"
            raise OpsConfigError(msg)
        out["include_git_folders"] = flag
    return out


def load_backup_settings(root: Path | str = ".") -> dict[str, object]:
    """Read ``[ops.backup]`` from ``bricksmith.toml`` under ``root``; a missing file or table yields no settings."""
    path = Path(root) / PROJECT_FILE
    if not path.is_file():
        return {}
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as error:
        msg = f"{PROJECT_FILE} is not valid TOML: {error}"
        raise OpsConfigError(msg) from None
    ops = data.get("ops", {})
    table = ops.get("backup", {}) if isinstance(ops, dict) else {}
    if not isinstance(table, dict):
        msg = f"{PROJECT_FILE}: [ops.backup] must be a table"
        raise OpsConfigError(msg)
    return parse_backup_table(table)  # pyright: ignore[reportUnknownArgumentType]


def build_config(settings: Mapping[str, object], overrides: Mapping[str, object]) -> BackupConfig:
    """Merge file settings with non-empty overrides (flags win) into a validated ``BackupConfig``."""
    merged = {**settings, **{key: value for key, value in overrides.items() if value not in (None, (), frozenset())}}
    volume = merged.get("volume")
    if not isinstance(volume, str):
        msg = "no volume: pass --volume or set [ops.backup] volume"
        raise OpsConfigError(msg)
    return BackupConfig(
        folders=tuple(cast("Iterable[str]", merged.get("folders", ()))),
        volume=volume,
        prefix=cast("str", merged.get("prefix", "")),
        extensions=cast("frozenset[str]", merged.get("extensions", DEFAULT_EXTENSIONS)),
        max_file_bytes=cast("int", merged.get("max_file_bytes", DEFAULT_MAX_FILE_BYTES)),
        include_git_folders=bool(merged.get("include_git_folders", False)),
    )
