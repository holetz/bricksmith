"""Publication gate: one verdict per staged table from quality checks, the stability light and the numbers contract.

A gate is declared per table or per group of tables. Each table of a staged run ends as ``passed``, ``failed`` or
``not_verified``; *not verified* (a check that could not run, a light that could not be read, a measure that could not
be pinned, an output no gate declares) is never read as passed: the gate is held for it unless the caller allows
unverified tables, and the report names it either way. The gate reads staging tables only and writes nothing.

```toml
name = "sales"

[[gate]]
name = "orders"
tables = ["core.sales.orders"]            # consumed names; several tables form a group
stability = "yellow"                      # worst light allowed ("green" or "yellow"); red never passes
numbers = "numbers.toml"                  # a numbers contract, relative to this file

[[gate.check]]
kind = "nullability"
columns = ["id"]
```
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from bricksmith.errors import EXIT_OK, EXIT_VALIDATION
from bricksmith.quality.checks import FAILED, PASSED, UNAVAILABLE, Check, run_check
from bricksmith.quality.errors import QualityError
from bricksmith.quality.numbers import NumbersContract, NumbersEvidence, NumbersSource, evaluate_contract
from bricksmith.quality.numbers import load_numbers_contract as _load_numbers

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

REPORT_VERSION = 1
NOT_VERIFIED = "not_verified"
PUBLISHABLE, HELD = "publishable", "held"
GREEN, YELLOW, RED = "green", "yellow", "red"
_RANK = {GREEN: 0, YELLOW: 1, RED: 2}
_ACCEPTED = "accepted"
_KEYS = {"name", "tables", "check", "stability", "stability_dataset", "numbers"}
_STATUS = {PASSED: PASSED, FAILED: FAILED, UNAVAILABLE: NOT_VERIFIED, NOT_VERIFIED: NOT_VERIFIED}


@dataclass(frozen=True)
class Light:
    """The stability light of a table: ``green``, ``yellow``, ``red`` or ``None`` (not read) with its period."""

    status: str | None
    period: str = ""
    reason: str = ""


class GateSource(Protocol):
    """Where a gate reads a staged table's data and its stability light."""

    def data(self, table: str) -> Any:  # noqa: ANN401 - Spark DataFrame or list of dict rows
        """Return the table's rows or DataFrame, or ``None`` when it cannot be read (missing, no access)."""
        ...

    def light(self, dataset: str) -> Light:
        """Return the table's stability light for the latest judged period."""
        ...


def light_from_rows(rows: Sequence[Mapping[str, Any]]) -> Light:
    """Judge ``results`` rows of one stability dataset: the worst status of the latest period, accepted rows aside."""
    counted = [r for r in rows if r.get("mark") != _ACCEPTED]
    if not rows:
        return Light(None, reason="no stability results stored")
    if not counted:
        return Light(None, reason="every stability result is held out by an accepted mark")
    period = max(str(r.get("period", "")) for r in counted)
    statuses = {str(r.get("status")) for r in counted if str(r.get("period", "")) == period}
    unknown = sorted(statuses - set(_RANK))
    if unknown:
        return Light(None, period, f"unknown stability status {', '.join(unknown)}")
    return Light(max(statuses, key=_RANK.__getitem__), period)


@dataclass(frozen=True)
class Gate:
    """One declared gate: a table or a group, with the requirements applied to each table."""

    name: str
    tables: tuple[str, ...]
    checks: tuple[Check, ...] = ()
    stability: str = ""
    stability_dataset: str = ""
    numbers: NumbersContract | None = None
    numbers_path: str = ""

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "checks": [c.to_dict() for c in self.checks],
            "name": self.name,
            "numbers": self.numbers.fingerprint if self.numbers else "",
            "stability": self.stability,
            "stability_dataset": self.stability_dataset,
            "tables": list(self.tables),
        }


@dataclass(frozen=True)
class GateDeclaration:
    """A named set of gates; each table belongs to at most one."""

    name: str
    gates: tuple[Gate, ...]

    def gate_of(self, table: str) -> Gate | None:
        """Return the gate that declares ``table``, or ``None``."""
        return next((g for g in self.gates if table in g.tables), None)

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {"gates": [g.to_dict() for g in self.gates], "name": self.name}


def _name(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        msg = f"{label} must be a non-empty string, got {value!r}"
        raise QualityError(msg)
    return value.strip()


def _table(value: object) -> str:
    name = _name(value, "gate table")
    if len(name.split(".")) != 3 or not all(name.split(".")):  # noqa: PLR2004 - catalog.schema.table
        msg = f"gate table {name!r} must be a catalog.schema.table name"
        raise QualityError(msg)
    return name


def _gate(raw: object, base: Path | None) -> Gate:
    if not isinstance(raw, dict):
        msg = "a gate must be a table"
        raise QualityError(msg)
    extra = sorted(set(raw) - _KEYS)  # pyright: ignore[reportUnknownArgumentType]
    if extra:
        msg = f"unknown gate field(s): {', '.join(extra)}"
        raise QualityError(msg)
    name = _name(raw.get("name"), "gate name")  # pyright: ignore[reportUnknownMemberType]
    tables = raw.get("tables")  # pyright: ignore[reportUnknownMemberType]
    if not isinstance(tables, list) or not tables:
        msg = f"gate {name!r} needs a non-empty tables list"
        raise QualityError(msg)
    names = tuple(_table(t) for t in tables)  # pyright: ignore[reportUnknownVariableType]
    if len(set(names)) != len(names):
        msg = f"gate {name!r} repeats a table"
        raise QualityError(msg)
    checks_raw = raw.get("check", [])  # pyright: ignore[reportUnknownMemberType]
    if not isinstance(checks_raw, list):
        msg = f"gate {name!r}: check must be a list of tables"
        raise QualityError(msg)
    stability = raw.get("stability", "")  # pyright: ignore[reportUnknownMemberType]
    if stability not in ("", GREEN, YELLOW):
        msg = f"gate {name!r}: stability must be 'green' or 'yellow' (red never passes), got {stability!r}"
        raise QualityError(msg)
    dataset = str(raw.get("stability_dataset", ""))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    if dataset and not stability:
        msg = f"gate {name!r}: stability_dataset needs stability"
        raise QualityError(msg)
    path = raw.get("numbers", "")  # pyright: ignore[reportUnknownMemberType]
    contract = _contract(name, path, base) if path else None
    checks = tuple(Check.from_dict(c) for c in checks_raw)  # pyright: ignore[reportUnknownVariableType]
    if not (checks or stability or contract):
        msg = f"gate {name!r} declares no check, stability or numbers requirement"
        raise QualityError(msg)
    return Gate(name, names, checks, stability, dataset, contract, str(path))  # pyright: ignore[reportUnknownArgumentType]


def _contract(gate: str, path: object, base: Path | None) -> NumbersContract:
    if not isinstance(path, str):
        msg = f"gate {gate!r}: numbers must be a path to a numbers contract"
        raise QualityError(msg)
    target = (base or Path()) / path
    try:
        text = target.read_text(encoding="utf-8")
    except OSError as error:
        msg = f"gate {gate!r}: cannot read numbers contract {path!r}: {error}"
        raise QualityError(msg) from None
    return _load_numbers(text, fmt="json" if target.suffix == ".json" else "toml")


def load_gate_declaration(text: str, *, fmt: str = "toml", base: Path | str | None = None) -> GateDeclaration:
    """Parse a declaration from TOML (``[[gate]]`` tables) or JSON (``gates`` list); refuse every mistake offline."""
    if fmt == "toml":
        import tomllib  # noqa: PLC0415

        try:
            raw: Any = tomllib.loads(text)
        except tomllib.TOMLDecodeError as error:
            msg = f"gate declaration is not valid TOML: {error}"
            raise QualityError(msg) from None
        gates = raw.get("gate", [])
    else:
        raw = json.loads(text)
        if not isinstance(raw, dict):
            msg = "a gate declaration must be an object with 'name' and 'gates'"
            raise QualityError(msg)
        gates = raw.get("gates", [])
    if not isinstance(gates, list):
        msg = "gates must be a list"
        raise QualityError(msg)
    directory = Path(base) if base is not None else None
    parsed = tuple(_gate(g, directory) for g in gates)  # pyright: ignore[reportUnknownVariableType]
    seen: dict[str, str] = {}
    for gate in parsed:
        for table in gate.tables:
            if table in seen:
                msg = f"table {table!r} is declared by gates {seen[table]!r} and {gate.name!r}"
                raise QualityError(msg)
            seen[table] = gate.name
    names = [g.name for g in parsed]
    if len(set(names)) != len(names):
        msg = "gate names must be unique"
        raise QualityError(msg)
    return GateDeclaration(_name(raw.get("name"), "declaration name"), parsed)


@dataclass(frozen=True)
class Item:
    """One requirement's outcome on one table: a check, the stability light or a numbers measure."""

    kind: str
    name: str
    status: str
    reason: str = ""
    observed: Mapping[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "kind": self.kind,
            "name": self.name,
            "observed": dict(sorted(self.observed.items())),
            "reason": self.reason,
            "status": self.status,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Item:
        """Rebuild an item from :meth:`to_dict` output."""
        return cls(data["kind"], data["name"], data["status"], data["reason"], dict(data["observed"]))


@dataclass(frozen=True)
class TableVerdict:
    """The verdict of one staged table: ``failed`` if any item failed, else ``not_verified`` if any is, else passed."""

    table: str
    staged: str
    gate: str
    items: tuple[Item, ...]

    @property
    def status(self) -> str:
        """``passed``, ``failed`` or ``not_verified``."""
        states = {i.status for i in self.items}
        if FAILED in states:
            return FAILED
        return PASSED if self.items and states == {PASSED} else NOT_VERIFIED

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form."""
        return {
            "gate": self.gate,
            "items": [i.to_dict() for i in self.items],
            "staged": self.staged,
            "status": self.status,
            "table": self.table,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TableVerdict:
        """Rebuild a verdict; a status that disagrees with its items is rejected."""
        verdict = cls(data["table"], data["staged"], data["gate"], tuple(Item.from_dict(i) for i in data["items"]))
        if data.get("status") != verdict.status:
            msg = f"verdict of {verdict.table!r} does not match its items"
            raise QualityError(msg)
        return verdict


@dataclass(frozen=True)
class GateReport:
    """What the gate concluded for a staged run; stable JSON, no timestamps, with a fingerprint."""

    name: str
    verdicts: tuple[TableVerdict, ...]
    numbers: Mapping[str, str]
    allow_unverified: bool = False

    @property
    def failed(self) -> tuple[str, ...]:
        """The tables that failed."""
        return tuple(v.table for v in self.verdicts if v.status == FAILED)

    @property
    def not_verified(self) -> tuple[str, ...]:
        """The tables that could not be verified."""
        return tuple(v.table for v in self.verdicts if v.status == NOT_VERIFIED)

    @property
    def verdict(self) -> str:
        """``held`` when a table failed or is not verified (unless allowed), else ``publishable``."""
        if self.failed or not self.verdicts:
            return HELD
        return HELD if self.not_verified and not self.allow_unverified else PUBLISHABLE

    @property
    def exit_code(self) -> int:
        """``0`` publishable, the documented validation exit code when held."""
        return EXIT_OK if self.verdict == PUBLISHABLE else EXIT_VALIDATION

    def _body(self) -> dict[str, object]:
        return {
            "allow_unverified": self.allow_unverified,
            "name": self.name,
            "numbers": dict(sorted(self.numbers.items())),
            "verdict": self.verdict,
            "verdicts": [v.to_dict() for v in sorted(self.verdicts, key=lambda v: v.table)],
            "version": REPORT_VERSION,
        }

    @property
    def fingerprint(self) -> str:
        """Return the SHA-256 of the canonical body."""
        return hashlib.sha256(json.dumps(self._body(), sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    def to_dict(self) -> dict[str, object]:
        """Return the serializable form including the fingerprint."""
        return {**self._body(), "fingerprint": self.fingerprint}

    def to_json(self) -> str:
        """Return stable, sorted JSON."""
        return json.dumps(self.to_dict(), indent=2, sort_keys=True)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> GateReport:
        """Rebuild a report; an unknown version or a fingerprint that does not match the body is rejected."""
        if data.get("version") != REPORT_VERSION:
            msg = f"unsupported gate report version {data.get('version')!r}; expected {REPORT_VERSION}"
            raise QualityError(msg)
        report = cls(
            data["name"],
            tuple(TableVerdict.from_dict(v) for v in data["verdicts"]),
            dict(data["numbers"]),
            bool(data["allow_unverified"]),
        )
        if data.get("fingerprint") != report.fingerprint:
            msg = "gate report fingerprint does not match its content"
            raise QualityError(msg)
        return report

    def to_text(self) -> str:
        """Return a short summary: one line per table, the reasons of anything that is not passed."""
        lines = [f"publication gate {self.name}: {self.verdict.upper()} ({self.fingerprint[:12]})"]
        for v in sorted(self.verdicts, key=lambda v: v.table):
            lines.append(f"  {v.table} -> {v.staged}: {v.status}")
            lines += [
                f"    {i.kind} {i.name}: {i.status}" + (f" ({i.reason})" if i.reason else "")
                for i in v.items
                if i.status != PASSED
            ]
        return "\n".join(lines)


def _check_items(gate: Gate, data: Any) -> list[Item]:  # noqa: ANN401 - rows or DataFrame
    items: list[Item] = []
    for check in gate.checks:
        if data is None:
            items.append(Item("check", check.name, NOT_VERIFIED, "staged table could not be read"))
            continue
        try:
            result = run_check(check, data)
        except Exception as error:  # noqa: BLE001 - a check that cannot run was not verified
            items.append(Item("check", check.name, NOT_VERIFIED, f"{type(error).__name__}: {error}"))
            continue
        items.append(Item("check", result.name, _STATUS[result.status], result.reason, result.observed))
    return items


def _light_item(gate: Gate, light: Light) -> Item:
    if light.status is None:
        return Item("stability", "light", NOT_VERIFIED, light.reason or "stability light not read")
    observed = {"period": light.period, "light": light.status}
    if _RANK[light.status] > _RANK[gate.stability]:
        reason = f"light {light.status} in {light.period} (worst allowed: {gate.stability})"
        return Item("stability", "light", FAILED, reason, observed)
    return Item("stability", "light", PASSED, "", observed)


def _numbers_items(evidence: NumbersEvidence) -> list[Item]:
    return [
        Item(
            "numbers",
            m.name,
            _STATUS[m.status],
            m.reason,
            {"pins": m.to_dict()["pins"], "evidence": evidence.fingerprint},
        )
        for m in evidence.measures
    ]


def evaluate_gate(
    declaration: GateDeclaration,
    outputs: Mapping[str, str],
    source: GateSource,
    numbers_source: NumbersSource | None = None,
    *,
    allow_unverified: bool = False,
) -> GateReport:
    """Judge every output (consumed name -> staging name) of a staged run and return the report.

    An output no gate declares is ``not_verified``; a declared table that is not an output is refused.
    """
    declared = {t for g in declaration.gates for t in g.tables}
    unknown = sorted(declared - set(outputs))
    if unknown:
        msg = f"gate declares table(s) the run does not output: {', '.join(unknown)}"
        raise QualityError(msg)
    evidence: dict[str, NumbersEvidence] = {}
    for gate in declaration.gates:
        if gate.numbers is not None and numbers_source is not None:
            evidence[gate.name] = evaluate_contract(numbers_source, gate.numbers)
    verdicts = []
    for table, staged in sorted(outputs.items()):
        gate = declaration.gate_of(table)
        if gate is None:
            item = Item("gate", "declaration", NOT_VERIFIED, "no gate declared for this output")
            verdicts.append(TableVerdict(table, staged, "", (item,)))
            continue
        items = _check_items(gate, source.data(staged) if gate.checks else None)
        if gate.stability:
            try:
                light = source.light(gate.stability_dataset or staged)
            except Exception as error:  # noqa: BLE001 - a light that cannot be read was not verified
                light = Light(None, reason=f"{type(error).__name__}: {error}")
            items.append(_light_item(gate, light))
        if gate.numbers is not None:
            if gate.name in evidence:
                items += _numbers_items(evidence[gate.name])
            else:
                items.append(Item("numbers", gate.numbers.name, NOT_VERIFIED, "no numbers source available"))
        verdicts.append(TableVerdict(table, staged, gate.name, tuple(items)))
    return GateReport(
        declaration.name,
        tuple(verdicts),
        {name: e.fingerprint for name, e in sorted(evidence.items())},
        allow_unverified,
    )
