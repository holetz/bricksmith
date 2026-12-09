"""Name the deployment units a diff reaches, so only those redeploy.

A unit is reached when the code its tasks import changed, a file under its bundle root changed, a Genie space file it
owns changed, or ``bricksmith.toml`` changed only in its pinned ``version``. Anything that makes the task selection give
up reaches every unit. Unlike task selection there is no downstream closure: a unit downstream reads tables, not code.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, cast

from bricksmith.affected.changes import Change, ChangeSet, base_text, changed_paths, project_files
from bricksmith.affected.select import PROJECT_FILE, _genie, _read, _Selection, load_affected_settings
from bricksmith.errors import ValidationError

if TYPE_CHECKING:
    from collections.abc import Mapping

    from bricksmith.affected.select import AffectedSettings
    from bricksmith.dab.spec import UnitSpec


@dataclass(frozen=True)
class UnitHit:
    """A unit the diff reaches and why."""

    name: str
    reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        """Return the stable serializable form."""
        return {"name": self.name, "reasons": list(self.reasons)}


@dataclass(frozen=True)
class UnitsReport:
    """The units a diff reaches. ``everything`` is set, with ``reasons``, when every unit is reached."""

    base: str
    merge_base: str
    changed: tuple[str, ...] = ()
    everything: bool = False
    reasons: tuple[str, ...] = ()
    units: tuple[UnitHit, ...] = ()
    findings: tuple[str, ...] = ()

    @property
    def names(self) -> tuple[str, ...]:
        """Return the reached units' names, sorted."""
        return tuple(hit.name for hit in self.units)

    def to_dict(self) -> dict[str, object]:
        """Return the stable serializable form."""
        return {
            "base": self.base,
            "changed": list(self.changed),
            "everything": self.everything,
            "findings": list(self.findings),
            "merge_base": self.merge_base,
            "reasons": list(self.reasons),
            "units": [hit.to_dict() for hit in self.units],
        }

    def to_text(self) -> str:
        """Return a short human summary."""
        lines = [f"base {self.base} (merge base {self.merge_base[:7]}): {len(self.changed)} changed path(s)"]
        lines += [f"everything: {reason}" for reason in self.reasons]
        lines.append(f"units ({len(self.units)}):")
        for hit in self.units:
            lines += [f"  {hit.name}", *(f"    {reason}" for reason in hit.reasons)]
        lines += [f"finding: {item}" for item in self.findings]
        return "\n".join(lines)


def _versions(data: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, str]] | None:
    """Split a parsed project file into everything but the unit versions, and the unit versions."""
    units = data.get("units", {})
    if not isinstance(units, dict):
        return None
    rest: dict[str, Any] = dict(data)
    stripped: dict[str, Any] = {}
    versions: dict[str, str] = {}
    for name, table in cast("dict[str, Any]", units).items():
        if not isinstance(table, dict):
            return None
        body = dict(cast("dict[str, Any]", table))
        versions[name] = str(body.pop("version", ""))
        stripped[name] = body
    rest["units"] = stripped
    return rest, versions


def pin_changes(old: str, new: str) -> dict[str, tuple[str, str]] | None:
    """Return ``{unit: (old version, new version)}`` when the two project files differ only in unit versions.

    ``None`` means something else differs (or a file does not parse): the change reaches every unit.
    """
    try:
        before, after = _versions(tomllib.loads(old)), _versions(tomllib.loads(new))
    except tomllib.TOMLDecodeError:
        return None
    if before is None or after is None or before[0] != after[0]:
        return None
    names = sorted(set(before[1]) | set(after[1]))
    return {
        name: (before[1].get(name, ""), after[1].get(name, ""))
        for name in names
        if before[1].get(name, "") != after[1].get(name, "")
    }


def _under(path: str, root: str) -> bool:
    return PurePosixPath(path).is_relative_to(root)


def select_units(root: Path | str, base: str, settings: AffectedSettings | None = None) -> UnitsReport:
    """Return the deployment units the working tree under ``root`` reaches against the merge base of ``base``.

    A project without ``[units]`` is refused: it is one bundle, and ``tasks affected`` already answers for it.
    """
    from bricksmith.dab.spec import load_settings  # noqa: PLC0415 - only when the selection runs
    from bricksmith.dab.units import task_units  # noqa: PLC0415
    from bricksmith.graph.build import load_graph  # noqa: PLC0415

    project = Path(root).resolve()
    bundle = load_settings(project)
    if not bundle.units:
        msg = "this project declares no deployment units: it is one bundle (run tasks affected without --units)"
        raise ValidationError(msg)
    changes = changed_paths(project, base)
    reasons: dict[str, list[str]] = {unit.name: [] for unit in bundle.units}
    kept = _unit_roots(changes, bundle.units, reasons)
    kept = _pins(project, changes, kept, reasons)
    chosen = settings if settings is not None else load_affected_settings(project)
    remaining = replace(changes, changes=kept)
    selection = _Selection(project, remaining, project_files(project), chosen)
    affected = selection.run()
    findings: list[str] = []
    graph = load_graph(project)
    owners = task_units(graph, bundle)
    if selection.reasons:
        for unit_reasons in reasons.values():
            unit_reasons.append("everything: a change reaches the whole project")
    for node in graph.tasks:
        if node.path in affected:
            if node.id in owners:
                reasons[owners[node.id]].append(f"task code: {node.id} ({node.path})")
            else:
                findings.append(f"{node.id}: changed task code, but no single unit selects the task")
    space_owner = {address: unit.name for unit in bundle.units for address in unit.owns}
    for key, name, _sources in _genie(project, findings):
        unit = space_owner.get(f"genie_spaces.{key}")
        if name in affected and unit is not None:
            reasons[unit].append(f"Genie space: {key} ({name})")
    return UnitsReport(
        base=changes.base,
        merge_base=changes.merge_base,
        changed=changes.paths,
        everything=bool(selection.reasons),
        reasons=tuple(selection.reasons),
        units=tuple(UnitHit(name, tuple(found)) for name, found in sorted(reasons.items()) if found),
        findings=tuple(findings),
    )


def _unit_roots(changes: ChangeSet, units: tuple[UnitSpec, ...], reasons: dict[str, list[str]]) -> tuple[Change, ...]:
    """Record changed files under a unit root for that unit; return the other changes."""
    kept: list[Change] = []
    for change in changes.changes:
        owner = next((unit.name for unit in units if _under(change.path, unit.root)), None)
        if owner is None:
            kept.append(change)
        else:
            reasons[owner].append(f"unit root: {change.path}")
    return tuple(kept)


def _pins(
    project: Path, changes: ChangeSet, kept: tuple[Change, ...], reasons: dict[str, list[str]]
) -> tuple[Change, ...]:
    """Record a project file change that only moves unit versions; return the changes left to classify."""
    if PROJECT_FILE not in changes.paths:
        return kept
    old = base_text(project, changes.merge_base, PROJECT_FILE)
    pins = pin_changes(old, _read(project, PROJECT_FILE)) if old is not None else None
    if pins is None:
        return kept
    for name, (before, after) in pins.items():
        if name in reasons:
            reasons[name].append(f"version pin: {before or 'none'} -> {after or 'none'}")
    return tuple(change for change in kept if change.path != PROJECT_FILE)


__all__ = ["UnitHit", "UnitsReport", "pin_changes", "select_units"]
