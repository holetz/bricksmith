"""Billed-usage collection for a project cost table: the statements and the attribution rule.

:mod:`~bricksmith.costs.collect` holds the statements and the row shaping over :mod:`bricksmith.billing`,
:mod:`~bricksmith.costs.attribution` the pure rule that ties a usage row to a declared project resource.
"""

from __future__ import annotations

from bricksmith.costs.attribution import UNATTRIBUTED, Resources, resolve

__all__ = ["UNATTRIBUTED", "Resources", "resolve"]
