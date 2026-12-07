"""Write provenance: which task, run, plan and code revision produced a table write.

The value travels in the Delta commit ``userMetadata`` (one JSON object under the ``bricksmith`` key) and, for the
latest write, in ``bricksmith.last_write.*`` table properties. Where the session refuses the commit-metadata setting
(Databricks serverless does), the properties commit is the record: its history entry lists the properties it set, so
the history still names the origin of each write, though the data commit itself carries no metadata. Reading never
writes.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from bricksmith.storage.sql import literal, quote

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

USER_METADATA_CONF = "spark.databricks.delta.commitInfo.userMetadata"
PROPERTY_PREFIX = "bricksmith.last_write."
FIELDS = ("task", "run", "plan", "revision")
#: The optional facts a write adds when it has them: the period key it wrote and the slice it was narrowed to.
COVERAGE = ("period", "slice")
UNKNOWN = "unknown"
_HISTORY_DEPTH = 20
#: How many commits :func:`read_history` scans, newest first.
HISTORY_LIMIT = 1000
#: Delta operations that change metadata or layout but no row.
_NO_DATA = frozenset({
    "SET TBLPROPERTIES", "UNSET TBLPROPERTIES", "OPTIMIZE", "VACUUM START", "VACUUM END", "ADD CONSTRAINT",
    "DROP CONSTRAINT", "CHANGE COLUMN", "SET COLUMN TAGS", "UNSET COLUMN TAGS", "SET TABLE TAGS",
    "UNSET TABLE TAGS", "ANALYZE", "UPGRADE PROTOCOL", "REORG", "CLUSTER BY",
})  # fmt: skip


@dataclass(frozen=True)
class WriteProvenance:
    """The four facts stored with every table write, and the period and slice it covered when it has them.

    ``period`` is the period key a period task wrote (empty otherwise); ``slice`` is ``dimension=values`` when the
    write was narrowed to part of the data (empty for a full write). Both are stored only when set.
    """

    task: str
    run: str
    plan: str
    revision: str
    period: str = ""
    slice: str = ""

    def to_dict(self) -> dict[str, str]:
        """Return the facts keyed by field name; ``period`` and ``slice`` only when set."""
        facts = {name: getattr(self, name) for name in FIELDS}
        return facts | {name: getattr(self, name) for name in COVERAGE if getattr(self, name)}

    def to_metadata(self, extra: Mapping[str, object] | None = None) -> str:
        """Return the stable ``userMetadata`` text; ``extra`` adds facts beside the four (e.g. a sandbox tag)."""
        body = {**(extra or {}), **self.to_dict()}
        return json.dumps({"bricksmith": body}, sort_keys=True, separators=(",", ":"))

    def properties(self) -> dict[str, str]:
        """Return the table properties that hold the latest write."""
        return {PROPERTY_PREFIX + name: value for name, value in self.to_dict().items()}

    @classmethod
    def from_mapping(cls, data: Mapping[str, object]) -> WriteProvenance:
        """Build from a mapping; a missing field becomes an empty string."""
        return cls(*(str(data.get(name, "")) for name in FIELDS + COVERAGE))

    @classmethod
    def from_metadata(cls, text: object) -> WriteProvenance | None:
        """Parse ``userMetadata`` written by :meth:`to_metadata`; anything else is ``None``."""
        if not isinstance(text, str):
            return None
        try:
            body = json.loads(text)
        except ValueError:
            return None
        inner = body.get("bricksmith") if isinstance(body, dict) else None
        return cls.from_mapping(inner) if isinstance(inner, dict) else None


def property_statement(target: str, provenance: WriteProvenance) -> str:
    """Return the ``ALTER TABLE`` that stores ``provenance`` as the table's latest-write properties."""
    pairs = ", ".join(f"{literal(key)} = {literal(value)}" for key, value in provenance.properties().items())
    return f"ALTER TABLE {quote(target)} SET TBLPROPERTIES ({pairs})"


def code_revision(cwd: str | None = None) -> str:
    """Return the Git commit of ``cwd`` (``+dirty`` with local edits), or ``unknown`` without a repository."""
    try:
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"],  # noqa: S607 - fixed argv, no shell
            cwd=cwd,
            capture_output=True,
            text=True,
            check=True,
            timeout=20,
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"],  # noqa: S607 - fixed argv, no shell
            cwd=cwd,
            capture_output=True,
            text=True,
            check=True,
            timeout=20,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return UNKNOWN
    return head + ("+dirty" if dirty else "") if head else UNKNOWN


def read_provenance(spark: Any, target: str) -> WriteProvenance | None:  # noqa: ANN401 - Spark session
    """Return the newest provenance in ``target``'s Delta history, or ``None`` (no history or none recorded)."""
    try:
        rows = spark.sql(f"DESCRIBE HISTORY {quote(target)} LIMIT {_HISTORY_DEPTH}").collect()
    except Exception:  # noqa: BLE001 - views and missing tables have no history
        return None
    for row in rows:
        found = WriteProvenance.from_metadata(_field(row, "userMetadata")) or _from_properties(row)
        if found is not None:
            return found
    return None


def _field(row: Any, name: str) -> object:  # noqa: ANN401 - a Spark Row
    try:
        return row[name]
    except (KeyError, ValueError, IndexError, AttributeError):
        return None


def _from_properties(row: Any) -> WriteProvenance | None:  # noqa: ANN401 - a Spark Row
    """Read the facts from a ``SET TBLPROPERTIES`` commit, the record kept where commit metadata is unavailable."""
    if _field(row, "operation") != "SET TBLPROPERTIES":
        return None
    parameters = _field(row, "operationParameters")
    raw = parameters.get("properties") if isinstance(parameters, dict) else None
    try:
        values = json.loads(raw) if isinstance(raw, str) else None
    except ValueError:
        return None
    if not isinstance(values, dict) or not any(k.startswith(PROPERTY_PREFIX) for k in values):
        return None
    return WriteProvenance.from_mapping({n: values.get(PROPERTY_PREFIX + n, "") for n in FIELDS + COVERAGE})


@dataclass(frozen=True)
class WriteEvent:
    """One commit of a table's history: when, which operation, whether it changed rows and the origin it names."""

    time: datetime | None
    operation: str
    data: bool
    provenance: WriteProvenance | None = None


def read_history(spark: Any, target: str, *, limit: int = HISTORY_LIMIT) -> tuple[WriteEvent, ...]:  # noqa: ANN401
    """Return the newest ``limit`` commits of ``target``, newest first; no history (a view, no table) is empty.

    A properties commit that names an origin gives it to the nearest older data commit that names none, the record
    kept where the session refused commit metadata; the properties commit itself stays listed and changes no data.
    """
    try:
        rows = spark.sql(f"DESCRIBE HISTORY {quote(target)} LIMIT {int(limit)}").collect()
    except Exception:  # noqa: BLE001 - views and missing tables have no history
        return ()
    events = [
        WriteEvent(
            _time(_field(row, "timestamp")),
            str(_field(row, "operation") or ""),
            str(_field(row, "operation") or "") not in _NO_DATA,
            WriteProvenance.from_metadata(_field(row, "userMetadata")) or _from_properties(row),
        )
        for row in rows
    ]
    events.sort(key=lambda e: e.time or datetime.min.replace(tzinfo=UTC), reverse=True)
    for index, stamp in enumerate(events):
        if stamp.data or stamp.provenance is None:
            continue
        older = next((i for i in range(index + 1, len(events)) if events[i].data), None)
        if older is not None and events[older].provenance is None:
            written = events[older]
            events[older] = WriteEvent(written.time, written.operation, written.data, stamp.provenance)
    return tuple(events)


def _time(value: object) -> datetime | None:
    """Return a commit timestamp as an aware datetime (naive values are taken as UTC)."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def read_all(spark: Any, targets: Iterable[str]) -> dict[str, WriteProvenance]:  # noqa: ANN401 - Spark session
    """Return the latest provenance of every target that has one."""
    found = {t: read_provenance(spark, t) for t in targets}
    return {t: p for t, p in found.items() if p is not None}
