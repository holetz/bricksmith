"""Sweep the sandbox target: list its tables and views, then (only when asked) drop the expired and the stale untagged.

The scope is the physical schemas the sandbox target gives the project's logical ``<catalog>/<schema>`` folders, as
this context names them. A sandbox schema that is also a physical schema of another declared target, or of no target,
refuses the sweep before anything is listed, and every drop re-checks the scope.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any, Protocol

from bricksmith.errors import ConfigError
from bricksmith.sandbox.config import SandboxConfig, load_sandbox
from bricksmith.sandbox.tag import SandboxTag, today_utc
from bricksmith.tasks.naming import resolve_naming
from bricksmith.tasks.project import PROJECT_FILE, load_project

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from bricksmith.context import ExecutionContext
    from bricksmith.tasks.project import Project

EXPIRED = "expired"
UNTAGGED = "untagged"
KEEP = "keep"
DROP = "drop"


@dataclass(frozen=True)
class SandboxObject:
    """One table or view found in a sandbox schema: its properties and when it last changed (``None``: unknown)."""

    full_name: str
    kind: str
    properties: Mapping[str, str] = field(default_factory=dict)
    changed: datetime | None = None


class CatalogLister(Protocol):
    """Lists and drops the objects of one schema."""

    def objects(self, catalog: str, schema: str) -> Sequence[SandboxObject] | None:
        """Return the schema's tables and views, or ``None`` when the schema does not exist."""
        ...

    def drop(self, full_name: str) -> None:
        """Drop one table or view."""
        ...


@dataclass(frozen=True)
class Decision:
    """What the sweep does with one object, and why."""

    full_name: str
    kind: str
    action: str
    reason: str
    tag: SandboxTag | None = None
    changed: datetime | None = None

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-ready form."""
        return {
            "name": self.full_name,
            "kind": self.kind,
            "action": self.action,
            "reason": self.reason,
            "tag": self.tag.to_dict() if self.tag else None,
            "changed": self.changed.isoformat() if self.changed else None,
        }


@dataclass(frozen=True)
class SweepReport:
    """The sweep of one sandbox target: its scope, every decision and what was dropped (nothing in a preview)."""

    target: str
    today: date
    schemas: tuple[str, ...]
    absent: tuple[str, ...]
    decisions: tuple[Decision, ...]
    applied: bool = False
    dropped: tuple[str, ...] = ()
    failed: tuple[tuple[str, str], ...] = ()

    @property
    def candidates(self) -> tuple[Decision, ...]:
        """Return the decisions to drop."""
        return tuple(d for d in self.decisions if d.action == DROP)

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-ready form."""
        return {
            "target": self.target,
            "today": self.today.isoformat(),
            "schemas": list(self.schemas),
            "absent": list(self.absent),
            "applied": self.applied,
            "candidates": [d.to_dict() for d in self.candidates],
            "kept": [d.to_dict() for d in self.decisions if d.action == KEEP],
            "dropped": list(self.dropped),
            "failed": [{"name": name, "error": error} for name, error in self.failed],
        }


def _logical_schemas(project: Project) -> list[tuple[str, str]]:
    base = project.catalogs_path
    if not base.is_dir():
        return []
    usable = [p for p in sorted(base.iterdir()) if p.is_dir() and p.name[0] not in "._"]
    return [(c.name, s.name) for c in usable for s in sorted(c.iterdir()) if s.is_dir() and s.name[0] not in "._"]


def sandbox_schemas(project: Project, execution: ExecutionContext, config: SandboxConfig) -> tuple[str, ...]:
    """Return the sandbox target's physical ``catalog.schema`` names, refusing any shared with another naming."""
    values = execution.naming
    sandbox = resolve_naming(project, config.target, values=values)
    others = [resolve_naming(project, None, values=values)] + [
        resolve_naming(project, name, values=values) for name in project.targets if name != config.target
    ]
    found: dict[str, str] = {}
    for catalog, schema in _logical_schemas(project):
        physical = f"{sandbox.catalog(catalog)}.{sandbox.schema(schema)}"
        for other in others:
            if physical.casefold() == f"{other.catalog(catalog)}.{other.schema(schema)}".casefold():
                where = f"target {other.target!r}" if other.target else "no target"
                msg = (
                    f"sandbox target {config.target!r} writes {physical}, which {where} also uses for "
                    f"{catalog}.{schema}; give the sandbox target its own prefix or mappings in {PROJECT_FILE}"
                )
                raise ConfigError(msg)
        found.setdefault(physical.casefold(), physical)
    return tuple(sorted(found.values()))


def decide(obj: SandboxObject, config: SandboxConfig, today: date) -> Decision:
    """Decide one object: an expired tag drops; no valid tag and unchanged for ``untagged_days`` drops; else kept."""
    tag = SandboxTag.from_properties(obj.properties)
    if tag is not None:
        action, reason = (DROP, EXPIRED) if tag.expires < today else (KEEP, "tagged until " + tag.expires.isoformat())
        return Decision(obj.full_name, obj.kind, action, reason, tag, obj.changed)
    if obj.changed is None:
        return Decision(obj.full_name, obj.kind, KEEP, "untagged, age unknown")
    age = (today - obj.changed.astimezone(UTC).date()).days
    if age > config.untagged_days:
        return Decision(obj.full_name, obj.kind, DROP, UNTAGGED, None, obj.changed)
    return Decision(obj.full_name, obj.kind, KEEP, f"untagged, changed {age} day(s) ago", None, obj.changed)


def sweep(
    project_root: Path | str,
    execution: ExecutionContext,
    lister: CatalogLister,
    *,
    apply: bool = False,
    today: date | None = None,
) -> SweepReport:
    """List the sandbox target's objects and decide each; with ``apply`` drop the candidates, else change nothing."""
    config = load_sandbox(project_root)
    if config is None:
        msg = f"{PROJECT_FILE} declares no [sandbox] table; set [sandbox] target to the developer target"
        raise ConfigError(msg)
    day = today or today_utc()
    schemas = sandbox_schemas(load_project(project_root), execution, config)
    absent: list[str] = []
    decisions: list[Decision] = []
    for name in schemas:
        catalog, schema = name.split(".", 1)
        found = lister.objects(catalog, schema)
        if found is None:
            absent.append(name)
            continue
        # Only objects whose own schema is this sandbox schema are ever decided, so only they can be dropped. Unity
        # Catalog stores names lowercase, so the schema compares case-insensitively.
        decisions.extend(
            decide(obj, config, day) for obj in found if obj.full_name.rpartition(".")[0].casefold() == name.casefold()
        )
    ordered = tuple(sorted(decisions, key=lambda d: d.full_name))
    dropped: list[str] = []
    failed: list[tuple[str, str]] = []
    if apply:
        for decision in (d for d in ordered if d.action == DROP):
            try:
                lister.drop(decision.full_name)
            except Exception as error:  # noqa: BLE001 - one failing drop must not lose the record of the others
                failed.append((decision.full_name, f"{type(error).__name__}: {error}"))
                continue
            dropped.append(decision.full_name)
    return SweepReport(config.target, day, schemas, tuple(absent), ordered, apply, tuple(dropped), tuple(failed))


def _millis(value: object) -> datetime | None:
    return datetime.fromtimestamp(value / 1000, UTC) if isinstance(value, int) and value > 0 else None


class WorkspaceLister:
    """A :class:`CatalogLister` over the Databricks workspace client's Unity Catalog tables API."""

    def __init__(self, client: Any) -> None:  # noqa: ANN401 - a databricks.sdk WorkspaceClient
        """Keep the client; nothing is called here."""
        self.client = client

    def objects(self, catalog: str, schema: str) -> list[SandboxObject] | None:
        """Return the schema's tables and views with their properties, or ``None`` when the schema does not exist."""
        try:
            infos = list(self.client.tables.list(catalog_name=catalog, schema_name=schema))
        except Exception as error:
            if type(error).__name__ in {"NotFound", "ResourceDoesNotExist"}:
                return None
            raise
        found = []
        for info in infos:
            kind = getattr(info.table_type, "value", info.table_type)
            changed = _millis(info.updated_at) or _millis(info.created_at)
            properties = {str(k): str(v) for k, v in (info.properties or {}).items()}
            found.append(SandboxObject(str(info.full_name), str(kind or "").lower(), properties, changed))
        return found

    def drop(self, full_name: str) -> None:
        """Drop one table or view."""
        self.client.tables.delete(full_name)
