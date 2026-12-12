"""Numbers contract: each published measure is tied to a check query at the source, with a tolerance and periods.

Both sides of a measure name the tables they read; every table is pinned to its current Delta version before any
query runs, so the comparison reads fixed versions and the evidence names them. Each measure answers ``passed``,
``failed`` or ``unavailable`` (not verified) with a reason, and the results feed the regression gate.
"""

from __future__ import annotations

import datetime as dt
import decimal
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from bricksmith.quality.checks import FAILED, PASSED, UNAVAILABLE, CheckResult
from bricksmith.quality.errors import QualityError
from bricksmith.quality.plan import Tolerance
from bricksmith.storage.sql import literal, quote

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

EVIDENCE_VERSION = 1
KIND = "numbers"
SIDES = ("published", "check")
PERIODS = "periods"
_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_TABLE = re.compile(r"^[^.\s]+\.[^.\s]+\.[^.\s]+$")


class NumbersSource(Protocol):
    """Where a contract reads table versions and query rows."""

    def version(self, table: str) -> int | None:
        """Return the table's current Delta version, or None when it cannot be pinned (a view, a missing table)."""
        ...

    def rows(self, sql: str) -> Sequence[Mapping[str, object]]:
        """Run ``sql`` and return its rows as mappings."""
        ...


def _text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        msg = f"{label} must be a non-empty string, got {value!r}"
        raise QualityError(msg)
    return value


@dataclass(frozen=True)
class Side:
    """One end of a measure: the tables it reads (alias to ``catalog.schema.table``) and its query."""

    tables: Mapping[str, str]
    query: str

    def validate(self, label: str) -> None:
        """Reject bad table names, unknown placeholders and unused aliases."""
        _text(self.query, f"{label} query")
        if not self.tables:
            msg = f"{label} must declare at least one table"
            raise QualityError(msg)
        for alias, table in self.tables.items():
            if not _PLACEHOLDER.fullmatch("{" + alias + "}") or alias == PERIODS:
                msg = f"{label} table alias {alias!r} must be an identifier other than {PERIODS!r}"
                raise QualityError(msg)
            if not isinstance(table, str) or not _TABLE.match(table):
                msg = f"{label} table {alias!r} must be catalog.schema.table, got {table!r}"
                raise QualityError(msg)
        used = set(_PLACEHOLDER.findall(self.query))
        unknown = sorted(used - set(self.tables) - {PERIODS})
        if unknown:
            msg = f"{label} query uses unknown placeholder(s): {', '.join(unknown)}"
            raise QualityError(msg)
        unused = sorted(set(self.tables) - used)
        if unused:
            msg = f"{label} declares table alias(es) its query never uses: {', '.join(unused)}"
            raise QualityError(msg)

    def render(self, versions: Mapping[str, int], periods: Sequence[str]) -> str:
        """Return the query with each alias pinned to its version and ``{periods}`` as SQL literals."""

        def replace(match: re.Match[str]) -> str:
            name = match.group(1)
            if name == PERIODS:
                return ", ".join(literal(p) for p in periods)
            table = self.tables[name]
            return f"{quote(table)} VERSION AS OF {int(versions[table])}"

        return _PLACEHOLDER.sub(replace, self.query)

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {"query": self.query, "tables": dict(sorted(self.tables.items()))}


@dataclass(frozen=True)
class Measure:
    """A published measure, its check query at the source, the tolerance and the periods compared."""

    name: str
    published: Side
    check: Side
    periods: tuple[str, ...]
    tolerance: Tolerance = field(default_factory=Tolerance)

    def __post_init__(self) -> None:
        """Validate the declaration."""
        _text(self.name, "measure name")
        if not self.periods:
            msg = f"measure {self.name!r} needs at least one period"
            raise QualityError(msg)
        for period in self.periods:
            _text(period, f"measure {self.name!r} period")
        if len(set(self.periods)) != len(self.periods):
            msg = f"measure {self.name!r} repeats a period"
            raise QualityError(msg)
        self.published.validate(f"measure {self.name!r} published side")
        self.check.validate(f"measure {self.name!r} check side")

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "check": self.check.to_dict(),
            "name": self.name,
            "periods": list(self.periods),
            "published": self.published.to_dict(),
            "tolerance": self.tolerance.to_dict(),
        }


@dataclass(frozen=True)
class NumbersContract:
    """A named set of measures."""

    name: str
    measures: tuple[Measure, ...]

    def __post_init__(self) -> None:
        """Reject an empty contract and duplicate measure names."""
        _text(self.name, "contract name")
        if not self.measures:
            msg = f"numbers contract {self.name!r} declares no measure"
            raise QualityError(msg)
        names = [m.name for m in self.measures]
        duplicates = sorted({n for n in names if names.count(n) > 1})
        if duplicates:
            msg = f"numbers contract {self.name!r} repeats measure(s): {', '.join(duplicates)}"
            raise QualityError(msg)

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {"measures": [m.to_dict() for m in self.measures], "name": self.name}

    @property
    def fingerprint(self) -> str:
        """Return the SHA-256 of the canonical declaration."""
        return _sha(self.to_dict())


def _sha(body: object) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _side(data: object, label: str) -> Side:
    if not isinstance(data, dict):
        msg = f"{label} must be a table with 'tables' and 'query'"
        raise QualityError(msg)
    extra = sorted(set(data) - {"tables", "query"})
    if extra:
        msg = f"{label} has unknown field(s): {', '.join(extra)}"
        raise QualityError(msg)
    tables = data.get("tables", {})
    if not isinstance(tables, dict):
        msg = f"{label} tables must map aliases to table names"
        raise QualityError(msg)
    return Side(dict(tables), data.get("query", ""))


def _tolerance(data: object, label: str) -> Tolerance:
    if data is None:
        return Tolerance()
    if not isinstance(data, dict) or set(data) - {"absolute", "relative"}:
        msg = f"{label} tolerance must be a table with 'absolute' and/or 'relative'"
        raise QualityError(msg)
    values = {}
    for key, value in data.items():
        if isinstance(value, bool) or not isinstance(value, int | float):
            msg = f"{label} tolerance {key} must be a number, got {value!r}"
            raise QualityError(msg)
        values[key] = float(value)
    return Tolerance(**values)


def _measure(data: object) -> Measure:
    if not isinstance(data, dict):
        msg = "each measure must be a table"
        raise QualityError(msg)
    name = _text(data.get("name"), "measure name")
    label = f"measure {name!r}"
    missing = [side for side in SIDES if side not in data]
    if missing:
        msg = f"{label} needs a {' and a '.join(missing)} side"
        raise QualityError(msg)
    extra = sorted(set(data) - {"name", "periods", "tolerance", *SIDES})
    if extra:
        msg = f"{label} has unknown field(s): {', '.join(extra)}"
        raise QualityError(msg)
    periods = data.get("periods", [])
    if not isinstance(periods, list):
        msg = f"{label} periods must be a list of strings"
        raise QualityError(msg)
    return Measure(
        name,
        _side(data["published"], f"{label} published side"),
        _side(data["check"], f"{label} check side"),
        tuple(periods),
        _tolerance(data.get("tolerance"), label),
    )


def load_numbers_contract(text: str, *, fmt: str = "toml") -> NumbersContract:
    """Parse a contract from TOML (``name`` and ``[[measure]]`` tables) or JSON (``name`` and ``measures``)."""
    if fmt == "toml":
        import tomllib  # noqa: PLC0415

        raw: Any = tomllib.loads(text)
        measures = raw.get("measure", [])
    else:
        raw = json.loads(text)
        if not isinstance(raw, dict):
            msg = "a numbers contract must be an object with 'name' and 'measures'"
            raise QualityError(msg)
        measures = raw.get("measures", [])
    if not isinstance(measures, list):
        msg = "measures must be a list"
        raise QualityError(msg)
    return NumbersContract(_text(raw.get("name"), "contract name"), tuple(_measure(m) for m in measures))


def _number(value: object) -> decimal.Decimal | None:
    """Return ``value`` as an exact Decimal (a float through its shortest repr), or None when null or not finite."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, float):
        value = decimal.Decimal(repr(value))
    elif isinstance(value, int):
        value = decimal.Decimal(value)
    if isinstance(value, decimal.Decimal):
        return value if value.is_finite() else None
    return None


def _exact(value: float) -> decimal.Decimal:
    return decimal.Decimal(repr(float(value)))


def _period(value: object) -> str:
    if isinstance(value, dt.date | dt.datetime):
        return value.isoformat()
    return str(value)


@dataclass(frozen=True)
class PeriodResult:
    """One period of a measure: both values, their difference and what the tolerance allowed."""

    period: str
    published: float | None
    check: float | None
    difference: float | None
    allowed: float | None
    within: bool
    reason: str = ""

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "allowed": self.allowed,
            "check": self.check,
            "difference": self.difference,
            "period": self.period,
            "published": self.published,
            "reason": self.reason,
            "within": self.within,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PeriodResult:
        """Rebuild from :meth:`to_dict` output."""
        return cls(
            data["period"],
            data["published"],
            data["check"],
            data["difference"],
            data["allowed"],
            data["within"],
            data["reason"],
        )


@dataclass(frozen=True)
class MeasureEvidence:
    """The outcome of one measure, with the table versions both sides were pinned to."""

    name: str
    status: str
    reason: str
    tolerance: Tolerance
    pins: Mapping[str, Mapping[str, int]]
    periods: tuple[PeriodResult, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "name": self.name,
            "periods": [p.to_dict() for p in self.periods],
            "pins": {side: dict(sorted(self.pins.get(side, {}).items())) for side in SIDES},
            "reason": self.reason,
            "status": self.status,
            "tolerance": self.tolerance.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> MeasureEvidence:
        """Rebuild from :meth:`to_dict` output."""
        return cls(
            data["name"],
            data["status"],
            data["reason"],
            Tolerance(**data["tolerance"]),
            {side: dict(data["pins"][side]) for side in SIDES},
            tuple(PeriodResult.from_dict(p) for p in data["periods"]),
        )

    def to_check_result(self) -> CheckResult:
        """Return the result the regression gate reads; ``observed`` carries the pinned versions."""
        return CheckResult(self.name, KIND, self.status, self.reason, {"pins": self.to_dict()["pins"]})


@dataclass(frozen=True)
class NumbersEvidence:
    """Versioned evidence of one contract evaluation. Stable JSON, no timestamps, with a fingerprint."""

    contract: str
    contract_fingerprint: str
    measures: tuple[MeasureEvidence, ...]

    def _body(self) -> dict[str, object]:
        return {
            "contract": self.contract,
            "contract_fingerprint": self.contract_fingerprint,
            "measures": [m.to_dict() for m in self.measures],
            "version": EVIDENCE_VERSION,
        }

    @property
    def fingerprint(self) -> str:
        """Return the SHA-256 of the canonical body."""
        return _sha(self._body())

    @property
    def passed(self) -> bool:
        """Tell whether every measure passed; an unavailable measure is not a pass."""
        return all(m.status == PASSED for m in self.measures)

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form including the fingerprint."""
        return {**self._body(), "fingerprint": self.fingerprint}

    def to_json(self) -> str:
        """Return stable, sorted JSON."""
        return json.dumps(self.to_dict(), indent=2, sort_keys=True)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> NumbersEvidence:
        """Rebuild evidence; an unknown version or a fingerprint that does not match the body is rejected."""
        if data.get("version") != EVIDENCE_VERSION:
            msg = f"unsupported numbers evidence version {data.get('version')!r}; expected {EVIDENCE_VERSION}"
            raise QualityError(msg)
        evidence = cls(
            data["contract"],
            data["contract_fingerprint"],
            tuple(MeasureEvidence.from_dict(m) for m in data["measures"]),
        )
        if data.get("fingerprint") != evidence.fingerprint:
            msg = "numbers evidence fingerprint does not match its content"
            raise QualityError(msg)
        return evidence

    def to_check_results(self) -> tuple[CheckResult, ...]:
        """Return one gate result per measure, in declaration order."""
        return tuple(m.to_check_result() for m in self.measures)

    def to_text(self) -> str:
        """Return a short human-readable summary naming the versions compared."""
        lines = [f"numbers {self.contract}: {'PASS' if self.passed else 'FAIL'} ({self.fingerprint[:12]})"]
        for m in self.measures:
            pins = "; ".join(
                f"{side} " + ", ".join(f"{t}@v{v}" for t, v in sorted(m.pins.get(side, {}).items())) for side in SIDES
            )
            lines.append(f"  {m.name}: {m.status}" + (f" ({m.reason})" if m.reason else "") + f" [{pins}]")
        return "\n".join(lines)


def _pin(source: NumbersSource, measure: Measure) -> tuple[dict[str, dict[str, int]], str]:
    pins: dict[str, dict[str, int]] = {side: {} for side in SIDES}
    unpinned = []
    for side in SIDES:
        for table in sorted(set(getattr(measure, side).tables.values())):
            version = source.version(table)
            if version is None:
                unpinned.append(table)
            else:
                pins[side][table] = int(version)
    reason = ""
    if unpinned:
        reason = (
            f"cannot pin {', '.join(unpinned)}: no Delta version (a view or a missing table); "
            "declare the Delta tables it reads"
        )
    return pins, reason


def _values(rows: Sequence[Mapping[str, object]], label: str) -> dict[str, list[object]]:
    out: dict[str, list[object]] = {}
    for row in rows:
        if "period" not in row or "value" not in row:
            msg = f"{label} query must return columns 'period' and 'value'"
            raise QualityError(msg)
        out.setdefault(_period(row["period"]), []).append(row["value"])
    return out


def _compare_period(period: str, published: list[object], check: list[object], tolerance: Tolerance) -> PeriodResult:
    problems = []
    for label, values in (("published", published), ("check", check)):
        if not values:
            problems.append(f"no {label} value")
        elif len(values) > 1:
            problems.append(f"{len(values)} {label} values")
    left = _number(published[0]) if len(published) == 1 else None
    right = _number(check[0]) if len(check) == 1 else None
    if not problems and (left is None or right is None):
        problems.append("a value is null or not a finite number")
    if problems or left is None or right is None:
        return PeriodResult(
            period,
            None if left is None else float(left),
            None if right is None else float(right),
            None,
            None,
            within=False,
            reason="; ".join(problems),
        )
    difference = abs(left - right)
    allowed = max(_exact(tolerance.absolute), _exact(tolerance.relative) * max(abs(left), abs(right)))
    within = difference <= allowed
    reason = "" if within else f"difference {float(difference):g} above allowed {float(allowed):g}"
    return PeriodResult(
        period, float(left), float(right), float(difference), float(allowed), within=within, reason=reason
    )


def evaluate_measure(source: NumbersSource, measure: Measure) -> MeasureEvidence:
    """Pin both sides, run both queries and compare each declared period under the tolerance."""
    pins, unpinned = _pin(source, measure)
    if unpinned:
        return MeasureEvidence(measure.name, UNAVAILABLE, unpinned, measure.tolerance, pins)
    found = {}
    for side in SIDES:
        sql = getattr(measure, side).render(pins[side], measure.periods)
        try:
            rows = source.rows(sql)
        except Exception as error:  # noqa: BLE001 - any query failure means the measure was not verified
            reason = f"{side} query failed: {type(error).__name__}: {error}"
            return MeasureEvidence(measure.name, UNAVAILABLE, reason, measure.tolerance, pins)
        try:
            found[side] = _values(rows, f"measure {measure.name!r} {side}")
        except QualityError as error:
            return MeasureEvidence(measure.name, UNAVAILABLE, str(error), measure.tolerance, pins)
    periods = tuple(
        _compare_period(p, found["published"].get(p, []), found["check"].get(p, []), measure.tolerance)
        for p in measure.periods
    )
    bad = [p for p in periods if not p.within]
    if not bad:
        return MeasureEvidence(measure.name, PASSED, "", measure.tolerance, pins, periods)
    reason = "; ".join(f"{p.period}: {p.reason}" for p in bad)
    return MeasureEvidence(measure.name, FAILED, reason, measure.tolerance, pins, periods)


def evaluate_contract(source: NumbersSource, contract: NumbersContract) -> NumbersEvidence:
    """Evaluate every measure of ``contract`` and return the versioned evidence."""
    measures = tuple(evaluate_measure(source, m) for m in contract.measures)
    return NumbersEvidence(contract.name, contract.fingerprint, measures)


def store_evidence(evidence: NumbersEvidence, directory: str | Path) -> Path:
    """Write ``<directory>/<contract>/<fingerprint>.json`` and return its path; equal evidence writes one file."""
    folder = Path(directory) / re.sub(r"[^A-Za-z0-9._-]", "_", evidence.contract)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{evidence.fingerprint}.json"
    path.write_text(evidence.to_json() + "\n", encoding="utf-8")
    return path


class SparkNumbersSource:
    """Read table versions from Delta history and run queries through a Spark session."""

    def __init__(self, spark: Any) -> None:  # noqa: ANN401 - Spark session
        """Wrap ``spark``."""
        self.spark = spark

    def version(self, table: str) -> int | None:
        """Return the table's current Delta version, or None for a view or a missing table."""
        from bricksmith.storage.history import current_version  # noqa: PLC0415

        return current_version(self.spark, table)

    def rows(self, sql: str) -> list[Mapping[str, object]]:
        """Run ``sql`` and return its rows as dictionaries."""
        return [row.asDict() for row in self.spark.sql(sql).collect()]
