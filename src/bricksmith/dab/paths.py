"""Stable folders for resources whose identity includes their folder (Genie spaces, dashboards).

Such a resource cannot move: a different folder recreates it. So the folder is declared once in ``[paths]`` and
never derived from a unit's name or root, nor from the bundle (``${bundle.name}``, ``${workspace.file_path}``).
:func:`apply_paths` puts the declared folder on each Genie space and reports what would make a folder unstable;
:func:`recreations` names, in a plan, the immutable-identity resources that would be recreated.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final

from bricksmith.dab.spec import IMMUTABLE_KINDS, load_settings, unstable_reference

if TYPE_CHECKING:
    from pathlib import Path

    from bricksmith.dab.genie import GenieSpaceSpec
    from bricksmith.dab.jobs import Findings
    from bricksmith.dab.plan import BundlePlan, ResourceChange
    from bricksmith.dab.spec import BundleSettings

#: Plan keys start with this prefix (``resources.genie_spaces.sales``).
_PREFIX: Final = "resources."


def apply_paths(settings: BundleSettings, specs: list[GenieSpaceSpec], findings: Findings) -> list[GenieSpaceSpec]:
    """Return ``specs`` with each declared folder set as its ``parent_path``; problems go to ``findings``.

    A declared folder that differs from the space's own ``parent_path`` is ``path_conflict``; a ``[paths]`` entry for a
    space the project does not declare is ``unknown_path``. With units declared, a ``parent_path`` that reads the
    bundle or workspace root is ``unstable_path``: it would move with the unit, and so recreate the space.
    """
    declared = {key.partition(".")[2]: path for key, path in settings.paths.items() if key.startswith("genie_spaces.")}
    keys = {spec.key for spec in specs}
    for key in sorted(set(declared) - keys):
        message = f"[paths] names genie_spaces.{key}, which is not declared"
        findings.error("unknown_path", f"genie_spaces.{key}", message)
    result: list[GenieSpaceSpec] = []
    for spec in specs:
        folder = declared.get(spec.key)
        if folder is not None and spec.parent_path and spec.parent_path != folder:
            message = f"[paths] says {folder} but the space declares parent_path {spec.parent_path}; keep one"
            findings.error("path_conflict", f"genie_spaces.{spec.key}", message)
        elif folder is not None:
            spec = replace(spec, parent_path=folder)  # noqa: PLW2901 - the declared folder wins when both agree or one is empty
        if settings.units and unstable_reference(spec.parent_path):
            message = (
                f"parent_path {spec.parent_path} follows the bundle, so a unit change recreates the space; "
                "declare a literal folder in [paths]"
            )
            findings.error("unstable_path", f"genie_spaces.{spec.key}", message)
        result.append(spec)
    return result


def folder(project: Path | str, address: str) -> str:
    """Return the folder ``[paths]`` declares for ``address`` (``dashboards.usage``), or ``""`` when none is."""
    return load_settings(project).paths.get(address, "")


def _kind(change: ResourceChange) -> str:
    return change.key.removeprefix(_PREFIX).partition(".")[0]


def recreations(plan: BundlePlan) -> tuple[str, ...]:
    """Return the addresses of immutable-identity resources the plan recreates (or deletes), sorted."""
    return tuple(
        change.key.removeprefix(_PREFIX)
        for change in plan.changes
        if _kind(change) in IMMUTABLE_KINDS and change.action in {"recreate", "delete"}
    )


def adoptable(plan: BundlePlan) -> tuple[str, ...]:
    """Return the addresses of immutable-identity resources the plan creates, which may already exist remotely."""
    return tuple(
        change.key.removeprefix(_PREFIX)
        for change in plan.changes
        if _kind(change) in IMMUTABLE_KINDS and change.action == "create"
    )


@dataclass(frozen=True)
class IdentityNotes:
    """What a plan says about resources whose folder is part of their identity."""

    recreations: tuple[str, ...] = ()
    adoptable: tuple[str, ...] = ()

    def payload(self) -> dict[str, list[str]]:
        """Return the machine-readable keys; a list with nothing in it is left out."""
        found = {"recreations": list(self.recreations), "adoptable": list(self.adoptable)}
        return {name: items for name, items in found.items() if items}

    def lines(self) -> list[str]:
        """Return the text lines: each recreation, then one hint when a create may already exist remotely."""
        found = [
            f"recreate: {address} (its folder is part of its identity; keep the folder declared in [paths])"
            for address in self.recreations
        ]
        if self.adoptable:
            names = ", ".join(self.adoptable)
            found.append(f"create: {names}; if it already exists in the workspace, bind it first with `bundle adopt`")
        return found


def identity_notes(plan: BundlePlan) -> IdentityNotes:
    """Return the notes for ``plan``."""
    return IdentityNotes(recreations(plan), adoptable(plan))
