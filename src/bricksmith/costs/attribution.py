"""The attribution rule: which declared project resource a billed usage row belongs to.

A pure function over mappings, so the cost table and the FinOps checks share it. A row is attributed to a declared job,
then to a declared warehouse, then to the first declared tag key it carries; a row matching none is ``unattributed``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

UNATTRIBUTED = "unattributed"
#: The declared resources of a project: job ids and SQL warehouse ids, each mapped to the key it is declared under.
Resources = Mapping[str, Mapping[str, str]]


def resolve(row: Mapping[str, object], resources: Resources, tag_keys: Sequence[str] = ()) -> str:
    """Return the attribution of ``row``: ``job:<key>``, ``warehouse:<key>``, ``tag:<key>=<value>`` or ``unattributed``.

    ``row`` carries ``job_id``, ``warehouse_id`` and ``tags`` (a mapping of tag key to value). ``resources`` maps
    ``"jobs"`` and ``"warehouses"`` to ``{platform id: declared key}``. ``tag_keys`` are tried in order and a tag
    with an empty value does not count.
    """
    for field, kind in (("job_id", "jobs"), ("warehouse_id", "warehouses")):
        identifier = row.get(field)
        key = resources.get(kind, {}).get(str(identifier)) if identifier else None
        if key is not None:
            return f"{kind[:-1]}:{key}"
    tags = row.get("tags")
    if isinstance(tags, dict):
        for tag in tag_keys:
            value = tags.get(tag)
            if value:
                return f"tag:{tag}={value}"
    return UNATTRIBUTED


__all__ = ["UNATTRIBUTED", "Resources", "resolve"]
