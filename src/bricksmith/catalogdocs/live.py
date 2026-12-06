"""Read each table's storage detail with one metadata-only ``DESCRIBE DETAIL``; never scans data."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from bricksmith.catalogdocs.model import TableDetail
from bricksmith.storage.sql import quote

if TYPE_CHECKING:
    from collections.abc import Iterable


def read_detail(spark: Any, target: str) -> TableDetail | None:  # noqa: ANN401 - Spark session
    """Return ``target``'s size, file count and partition columns, or ``None`` when it cannot be described."""
    try:
        rows = spark.sql(f"DESCRIBE DETAIL {quote(target)}").collect()
        row = rows[0]
        size, files, partitions = row["sizeInBytes"], row["numFiles"], row["partitionColumns"]
    except Exception:  # noqa: BLE001 - a missing table, a view or a runtime without these fields
        return None
    if not isinstance(size, int) or not isinstance(files, int):
        return None
    return TableDetail(size, files, tuple(str(c) for c in partitions or ()))


def read_details(spark: Any, targets: Iterable[str]) -> dict[str, TableDetail]:  # noqa: ANN401 - Spark session
    """Return the detail of every target that could be described."""
    found = {t: read_detail(spark, t) for t in targets}
    return {t: d for t, d in found.items() if d is not None}
