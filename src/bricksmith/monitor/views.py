"""Run the dashboard view and serving statements of a monitor while other tasks may be reading the same views.

Job tasks that share a scope run in separate processes, and ``CREATE OR REPLACE VIEW`` makes a view briefly absent to
the others. So a view is written only when its definition changed: the statement that creates it stamps a fingerprint
of the definition in the :data:`PROPERTY` view property, and a view carrying the current one is left untouched. The
writes that remain (a first creation, a new definition) and the statements that read views are retried when they meet
a view mid-replacement.
"""

from __future__ import annotations

import hashlib
import json
import time
from typing import TYPE_CHECKING, Any

from bricksmith.monitor.retry import pause_before_retry

if TYPE_CHECKING:
    from collections.abc import Mapping

#: The view property that holds the fingerprint of the definition the view was created from.
PROPERTY = "bricksmith.definition"
ATTEMPTS = 3
_VIEW = "CREATE OR REPLACE VIEW "
_MISSING = "TABLE_OR_VIEW_NOT_FOUND"


def fingerprint(statement: str, schemas: Mapping[str, Mapping[str, str]]) -> str:
    """Return the fingerprint of a view definition over tables with ``schemas``.

    The schemas count because a view binds the columns of a ``SELECT *`` when it is created.
    """
    text = statement + json.dumps(schemas, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def stamped(statement: str, value: str) -> str:
    """Return a ``CREATE OR REPLACE VIEW`` statement that also stores ``value`` in :data:`PROPERTY`."""
    head, body = statement.split(" AS", 1)
    return f"{head}\nTBLPROPERTIES ('{PROPERTY}' = '{value}') AS{body}"


def _is_current(spark: Any, name: str, value: str) -> bool:  # noqa: ANN401 - a Spark session
    try:
        catalog = getattr(spark, "catalog", None)
        if catalog is not None and not catalog.tableExists(name):
            return False  # reading the properties of a missing view makes the Spark client log an error
        rows = spark.sql(f"SHOW TBLPROPERTIES {name}").collect()
        return any(row["key"] == PROPERTY and row["value"] == value for row in rows)
    except Exception:  # noqa: BLE001 - a view that cannot be inspected is written again
        return False


def _pause(error: BaseException, attempt: int) -> float | None:
    if _MISSING in str(error).upper():
        return float(attempt)
    return pause_before_retry(error, attempt)


def execute_statement(spark: Any, statement: str, schemas: Mapping[str, Mapping[str, str]]) -> None:  # noqa: ANN401
    """Run a view or serving statement of a monitor whose tables have ``schemas``; raise the last error.

    A view that already carries the current definition is not replaced.
    """
    name = value = ""
    if statement.startswith(_VIEW):
        name = statement[len(_VIEW) :].split(" AS", 1)[0].strip()
        value = fingerprint(statement, schemas)
    for attempt in range(1, ATTEMPTS + 1):
        if name and _is_current(spark, name, value):
            return
        try:
            spark.sql(stamped(statement, value) if name else statement)
        except Exception as error:
            pause = _pause(error, attempt)
            if pause is None or attempt == ATTEMPTS:
                raise
            time.sleep(pause)
        else:
            return


__all__ = ["ATTEMPTS", "PROPERTY", "execute_statement", "fingerprint", "stamped"]
