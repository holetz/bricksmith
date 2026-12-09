"""Select what a git diff affects: tasks downstream of the changed code, then Genie spaces, dashboards, docs and tests.

The selection is offline and static (git, :mod:`ast` and the task graph); nothing here imports Spark or reaches a
workspace. See :func:`bricksmith.affected.select.select_affected`.
"""

from typing import TYPE_CHECKING

from bricksmith._lazy import lazy_exports

if TYPE_CHECKING:
    from bricksmith.affected.changes import Change, ChangeSet, changed_paths, project_files
    from bricksmith.affected.imports import ImportGraph, build_import_graph
    from bricksmith.affected.select import (
        AffectedReport,
        AffectedSettings,
        load_affected_settings,
        select_affected,
        select_from,
        spaces_reading,
    )
    from bricksmith.affected.units import UnitHit, UnitsReport, select_units

__all__ = [
    "AffectedReport",
    "AffectedSettings",
    "Change",
    "ChangeSet",
    "ImportGraph",
    "UnitHit",
    "UnitsReport",
    "build_import_graph",
    "changed_paths",
    "load_affected_settings",
    "project_files",
    "select_affected",
    "select_from",
    "select_units",
    "spaces_reading",
]

__getattr__, __dir__ = lazy_exports(
    __name__,
    {
        "AffectedReport": ".select",
        "AffectedSettings": ".select",
        "Change": ".changes",
        "ChangeSet": ".changes",
        "ImportGraph": ".imports",
        "UnitHit": ".units",
        "UnitsReport": ".units",
        "build_import_graph": ".imports",
        "changed_paths": ".changes",
        "load_affected_settings": ".select",
        "project_files": ".changes",
        "select_affected": ".select",
        "select_from": ".select",
        "select_units": ".units",
        "spaces_reading": ".select",
    },
)
