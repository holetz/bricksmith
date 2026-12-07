"""Check a project's Genie spaces against the workspace before deploying them.

:func:`check_spaces` reads the tables and SQL functions each rendered space names and the folder it is placed in,
and asks a :class:`Workspace` port whether they exist. :func:`create_folders` is the only write here, and the CLI
calls it only with ``--apply``. :func:`inventory` matches the spaces deployed in the workspace to the declarations
by title. :class:`SdkWorkspace` adapts a Databricks ``WorkspaceClient``; tests use an in-memory fake.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from bricksmith.context import ExecutionContext
    from bricksmith.dab.model import GenieSpaceResource


class Workspace(Protocol):
    """What the preflight needs from a workspace."""

    def table_exists(self, name: str) -> bool:
        """Whether the Unity Catalog table or view ``catalog.schema.name`` exists."""
        ...

    def function_exists(self, name: str) -> bool:
        """Whether the Unity Catalog function ``catalog.schema.name`` exists."""
        ...

    def folder_exists(self, path: str) -> bool:
        """Whether ``path`` is an existing workspace folder."""
        ...

    def make_folder(self, path: str) -> None:
        """Create ``path`` and its missing parents."""
        ...

    def spaces(self) -> list[tuple[str, str]]:
        """Return ``(space id, title)`` of every space the caller can see."""
        ...


class Folder(StrEnum):
    """State of a space's parent folder."""

    DEFAULT = "default"  # no parent_path: the workspace's own default
    EXISTS = "exists"
    MISSING = "missing"
    CREATED = "created"
    UNCHECKED = "unchecked"  # holds a bundle variable that cannot be resolved here


@dataclass(frozen=True)
class SpaceCheck:
    """What one declared space names that the workspace lacks."""

    key: str
    title: str
    parent_path: str
    folder: Folder
    missing_tables: tuple[str, ...] = ()
    missing_functions: tuple[str, ...] = ()

    @property
    def blocked(self) -> bool:
        """Whether a missing table or function makes the space undeployable."""
        return bool(self.missing_tables or self.missing_functions)

    def to_dict(self) -> dict[str, Any]:
        """Return the check as JSON-able fields."""
        found = asdict(self)
        found["folder"] = str(self.folder)
        found["missing_tables"] = list(self.missing_tables)
        found["missing_functions"] = list(self.missing_functions)
        return found

    def text(self) -> str:
        """Return one line per finding of the space."""
        folder = {
            Folder.DEFAULT: "folder: workspace default",
            Folder.EXISTS: f"folder {self.parent_path}: exists",
            Folder.MISSING: f"folder {self.parent_path}: missing (would create with --apply)",
            Folder.CREATED: f"folder {self.parent_path}: created",
            Folder.UNCHECKED: f"folder {self.parent_path}: unchecked (bundle variable)",
        }[self.folder]
        lines = [f"genie_space {self.key} ({self.title!r}): {'BLOCKED' if self.blocked else 'ok'}", f"  {folder}"]
        lines += [f"  missing table {name}" for name in self.missing_tables]
        lines += [f"  missing function {name}" for name in self.missing_functions]
        return "\n".join(lines)


@dataclass(frozen=True)
class Inventory:
    """Deployed spaces matched to declarations by title."""

    matched: dict[str, str] = field(default_factory=dict)  # declared key -> space id
    not_deployed: tuple[str, ...] = ()  # declared keys
    undeclared: tuple[tuple[str, str], ...] = ()  # (space id, title)
    ambiguous: dict[str, tuple[str, ...]] = field(default_factory=dict)  # declared key -> space ids

    def to_dict(self) -> dict[str, Any]:
        """Return the inventory as JSON-able fields."""
        return {
            "ambiguous": {key: list(ids) for key, ids in self.ambiguous.items()},
            "matched": dict(self.matched),
            "not_deployed": list(self.not_deployed),
            "undeclared": [{"id": space, "title": title} for space, title in self.undeclared],
        }

    def text(self) -> str:
        """Return the inventory as lines."""
        lines = ["inventory:"]
        lines += [f"  matched {key} -> {space}" for key, space in sorted(self.matched.items())]
        lines += [f"  not deployed {key}" for key in self.not_deployed]
        lines += [f"  ambiguous {key}: {', '.join(ids)}" for key, ids in sorted(self.ambiguous.items())]
        lines += [f"  undeclared {space} ({title!r})" for space, title in self.undeclared]
        return "\n".join(lines)


@dataclass(frozen=True)
class Adoption:
    """A declared space the plan would create although a deployed space already carries its title."""

    key: str
    space_id: str
    title: str

    @property
    def bind(self) -> str:
        """The Databricks CLI call that adopts the existing space into the bundle's state instead of duplicating it."""
        return f"databricks bundle deployment bind {self.key} {self.space_id}"

    def to_dict(self) -> dict[str, Any]:
        """Return the adoption as JSON-able fields."""
        return {"bind": self.bind, "key": self.key, "space_id": self.space_id, "title": self.title}

    def text(self) -> str:
        """Return the adoption as one line."""
        return f"  adopt {self.key} ({self.title!r}): the plan would duplicate space {self.space_id}; run `{self.bind}`"


def adoptions(created: Iterable[str], found: Inventory, spaces: Iterable[GenieSpaceResource]) -> list[Adoption]:
    """Return the matched spaces whose bundle resource key is in ``created`` (the keys the plan would create)."""
    titles = {space.key: space.title for space in spaces}
    wanted = set(created)
    return [
        Adoption(key, space_id, titles.get(key, "")) for key, space_id in sorted(found.matched.items()) if key in wanted
    ]


@dataclass(frozen=True)
class Ambiguity:
    """A declared space the plan would create although two or more deployed spaces already carry its title."""

    key: str
    title: str
    space_ids: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        """Return the ambiguity as JSON-able fields."""
        return {"key": self.key, "space_ids": list(self.space_ids), "title": self.title}

    def text(self) -> str:
        """Return the ambiguity as one line."""
        return (
            f"  ambiguous {self.key} ({self.title!r}): the plan would add a copy beside spaces "
            f"{', '.join(self.space_ids)}; keep one, then run `databricks bundle deployment bind {self.key} <id>`"
        )


def ambiguities(created: Iterable[str], found: Inventory, spaces: Iterable[GenieSpaceResource]) -> list[Ambiguity]:
    """Return the ambiguous title matches whose key is in ``created`` (the keys the plan would create)."""
    titles = {space.key: space.title for space in spaces}
    wanted = set(created)
    return [
        Ambiguity(key, titles.get(key, ""), tuple(ids)) for key, ids in sorted(found.ambiguous.items()) if key in wanted
    ]


def named_objects(space: GenieSpaceResource) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return the sorted table (and metric view) and function identifiers a rendered space names."""
    body = json.loads(space.serialized_space)
    sources = body.get("data_sources", {})
    tables = {entry["identifier"] for kind in ("tables", "metric_views") for entry in sources.get(kind, ())}
    functions = {entry["identifier"] for entry in body.get("instructions", {}).get("sql_functions", ())}
    return tuple(sorted(tables)), tuple(sorted(functions))


def _folder(workspace: Workspace, path: str) -> Folder:
    if not path:
        return Folder.DEFAULT
    if "${" in path:
        return Folder.UNCHECKED
    return Folder.EXISTS if workspace.folder_exists(path) else Folder.MISSING


def check_spaces(spaces: Sequence[GenieSpaceResource], workspace: Workspace) -> list[SpaceCheck]:
    """Check every space's tables, functions and parent folder; each name is asked once. Nothing is written."""
    tables: dict[str, bool] = {}
    functions: dict[str, bool] = {}
    folders: dict[str, Folder] = {}
    checks: list[SpaceCheck] = []
    for space in spaces:
        table_names, function_names = named_objects(space)
        for name in table_names:
            if name not in tables:
                tables[name] = workspace.table_exists(name)
        for name in function_names:
            if name not in functions:
                functions[name] = workspace.function_exists(name)
        if space.parent_path not in folders:
            folders[space.parent_path] = _folder(workspace, space.parent_path)
        checks.append(
            SpaceCheck(
                key=space.key,
                title=space.title,
                parent_path=space.parent_path,
                folder=folders[space.parent_path],
                missing_tables=tuple(name for name in table_names if not tables[name]),
                missing_functions=tuple(name for name in function_names if not functions[name]),
            )
        )
    return checks


def create_folders(checks: Sequence[SpaceCheck], workspace: Workspace) -> tuple[list[SpaceCheck], list[str]]:
    """Create each missing parent folder once; return the updated checks and the folders created."""
    created: list[str] = []
    for check in checks:
        if check.folder == Folder.MISSING and check.parent_path not in created:
            workspace.make_folder(check.parent_path)
            created.append(check.parent_path)
    updated = [
        SpaceCheck(**{**asdict(check), "folder": Folder.CREATED}) if check.parent_path in created else check
        for check in checks
    ]
    return updated, created


def inventory(spaces: Iterable[GenieSpaceResource], remote: Iterable[tuple[str, str]]) -> Inventory:
    """Match deployed spaces to declarations by exact title."""
    by_title: dict[str, list[str]] = {}
    titles: dict[str, str] = {}
    for space_id, title in remote:
        by_title.setdefault(title, []).append(space_id)
        titles[space_id] = title
    matched: dict[str, str] = {}
    ambiguous: dict[str, tuple[str, ...]] = {}
    missing: list[str] = []
    claimed: set[str] = set()
    for space in spaces:
        ids = sorted(by_title.get(space.title, ()))
        claimed.update(ids)
        if len(ids) == 1:
            matched[space.key] = ids[0]
        elif ids:
            ambiguous[space.key] = tuple(ids)
        else:
            missing.append(space.key)
    undeclared = tuple(sorted((space_id, titles[space_id]) for space_id in titles if space_id not in claimed))
    return Inventory(matched, tuple(sorted(missing)), undeclared, ambiguous)


def _value(raw: object, *names: str) -> Any:  # noqa: ANN401 - SDK objects or mappings
    for name in names:
        found = raw.get(name) if isinstance(raw, dict) else getattr(raw, name, None)
        if found is not None:
            return found
    return None


class SdkWorkspace:
    """:class:`Workspace` over a Databricks SDK ``WorkspaceClient``; a not-found error reads as absent."""

    def __init__(self, client: Any) -> None:  # noqa: ANN401 - a WorkspaceClient or a fake
        """Wrap ``client``."""
        self.client = client

    @staticmethod
    def _not_found(error: Exception) -> bool:
        names = {cls.__name__ for cls in type(error).__mro__}
        return bool(names & {"NotFound", "ResourceDoesNotExist"})

    def table_exists(self, name: str) -> bool:
        """Ask ``tables.exists``."""
        return bool(_value(self.client.tables.exists(full_name=name), "table_exists"))

    def function_exists(self, name: str) -> bool:
        """Read the function; not found is ``False``."""
        try:
            self.client.functions.get(name=name)
        except Exception as error:
            if self._not_found(error):
                return False
            raise
        return True

    def folder_exists(self, path: str) -> bool:
        """Read the path's status; a folder (or repo) exists, not found or a file is ``False``."""
        try:
            status = self.client.workspace.get_status(path=path)
        except Exception as error:
            if self._not_found(error):
                return False
            raise
        kind = _value(status, "object_type")
        return str(getattr(kind, "value", kind)) in {"DIRECTORY", "REPO"}

    def make_folder(self, path: str) -> None:
        """Create the folder with ``workspace.mkdirs``."""
        self.client.workspace.mkdirs(path=path)

    def spaces(self) -> list[tuple[str, str]]:
        """List every space, following page tokens."""
        found: list[tuple[str, str]] = []
        token: str | None = None
        while True:
            page = self.client.genie.list_spaces(page_token=token)
            found.extend(
                (str(_value(raw, "space_id", "id") or ""), str(_value(raw, "title") or ""))
                for raw in _value(page, "spaces") or ()
            )
            token = _value(page, "next_page_token")
            if not token:
                return found


def connect(context: ExecutionContext) -> Workspace:
    """Build the SDK-backed workspace port for ``context`` (the ``sdk`` extra is imported here)."""
    from bricksmith.clients import Clients  # noqa: PLC0415 - heavy integration loaded where used

    return SdkWorkspace(Clients(context).workspace())
