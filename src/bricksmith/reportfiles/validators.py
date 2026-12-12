"""Validators for finished report files in JSON; each answers passed, failed or not verified with the reason.

``not_verified`` means the validator could not run here or has nothing to check (the extra is missing, an
auxiliary input is absent, the file holds nothing the validator applies to); it is never counted as passed. A
defect of the report file itself, invalid JSON included, is ``failed``. Standard library only: the schema
validator imports ``jsonschema`` inside its function.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from pathlib import Path

PASSED = "passed"
FAILED = "failed"
NOT_VERIFIED = "not_verified"

SCHEMA_RULE = "report_file.schema"
DUPLICATE_REFERENCE = "report_file.duplicate_reference"
UNKNOWN_ENTITY = "report_file.unknown_entity"
UNKNOWN_FIELD = "report_file.unknown_field"
PARITY = "report_file.parity"

Json = Any  # a parsed JSON value: the validators inspect shape at run time

EXTRA_HINT = "the 'jsonschema' package is not installed (install the 'report-files' extra: bricksmith[report-files])"
_MAX_DIFFERENCES = 20


@dataclass(frozen=True)
class Finding:
    """One violation found in one report file."""

    rule: str
    message: str

    def to_dict(self) -> dict[str, str]:
        """Return the finding as a plain mapping."""
        return {"rule": self.rule, "message": self.message}


@dataclass(frozen=True)
class Verdict:
    """The answer of one validator for one file: ``passed``, ``failed`` or ``not_verified`` with reasons."""

    validator: str
    file: str
    verdict: str
    findings: tuple[Finding, ...] = ()
    reasons: tuple[str, ...] = field(default_factory=tuple)

    @property
    def ok(self) -> bool:
        """Tell whether the file passed; ``failed`` and ``not_verified`` are both ``False``."""
        return self.verdict == PASSED

    def to_dict(self) -> dict[str, object]:
        """Return the verdict as a JSON-ready mapping."""
        return {
            "validator": self.validator,
            "file": self.file,
            "verdict": self.verdict,
            "findings": [finding.to_dict() for finding in self.findings],
            "reasons": list(self.reasons),
        }

    def to_text(self) -> str:
        """Return a readable summary, one line per finding or reason."""
        lines = [f"{self.verdict}: {self.validator} {self.file}"]
        lines.extend(f"  {finding.rule}: {finding.message}" for finding in self.findings)
        lines.extend(f"  not verified: {reason}" for reason in self.reasons)
        return "\n".join(lines)


def _not_verified(validator: str, file: Path, *reasons: str) -> Verdict:
    return Verdict(validator, str(file), NOT_VERIFIED, reasons=reasons)


def _decide(validator: str, file: Path, findings: list[Finding]) -> Verdict:
    return Verdict(validator, str(file), FAILED if findings else PASSED, findings=tuple(findings))


def _load(path: Path, role: str) -> tuple[Json, str | None, str | None]:
    """Read a JSON file: return ``(document, unreadable_reason, invalid_reason)``."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        return None, f"{role} {str(path)!r} cannot be read: {error}", None
    try:
        return json.loads(text), None, None
    except json.JSONDecodeError as error:
        return None, None, f"{role} {str(path)!r} is not valid JSON: {error}"


def _objects(node: Json) -> Iterator[dict[str, Json]]:
    """Yield every JSON object in the document, the root included."""
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _objects(value)
    elif isinstance(node, list):
        for value in node:
            yield from _objects(value)


def _pointer(parts: Iterable[str | int]) -> str:
    return "".join("/" + str(part).replace("~", "~0").replace("/", "~1") for part in parts)


def validate_schema(file: Path, schema: Path) -> Verdict:
    """Validate ``file`` against the JSON Schema in ``schema``; needs the ``report-files`` extra."""
    name = "schema"
    try:
        from jsonschema import SchemaError  # noqa: PLC0415
        from jsonschema.validators import validator_for  # noqa: PLC0415
    except ImportError:
        return _not_verified(name, file, EXTRA_HINT)
    schema_doc, unreadable, invalid = _load(schema, "schema")
    if unreadable or invalid:
        return _not_verified(name, file, unreadable or invalid or "")
    document, unreadable, invalid = _load(file, "report file")
    if unreadable:
        return _not_verified(name, file, unreadable)
    if invalid:
        return Verdict(name, str(file), FAILED, findings=(Finding(SCHEMA_RULE, invalid),))
    validator_class = validator_for(schema_doc)
    try:
        validator_class.check_schema(schema_doc)
    except SchemaError as error:
        return _not_verified(name, file, f"schema {str(schema)!r} is not a valid JSON Schema: {error.message}")
    errors = sorted(validator_class(schema_doc).iter_errors(document), key=lambda error: list(map(str, error.path)))
    findings = [Finding(SCHEMA_RULE, f"{_pointer(error.absolute_path) or '/'}: {error.message}") for error in errors]
    return _decide(name, file, findings)


def validate_references(file: Path, key: str = "id") -> Verdict:
    """Require the values of ``key`` to be unique across every object of ``file``."""
    name = "references"
    document, unreadable, invalid = _load(file, "report file")
    if unreadable:
        return _not_verified(name, file, unreadable)
    if invalid:
        return Verdict(name, str(file), FAILED, findings=(Finding(DUPLICATE_REFERENCE, invalid),))
    raw = [item[key] for item in _objects(document) if key in item and not isinstance(item[key], dict | list)]
    if not raw:
        return _not_verified(name, file, f"no object carries the key {key!r}: there is nothing to check")
    # The canonical JSON form keeps the type: 1, "1", true and "True" are four different ids.
    shown: dict[str, Json] = {}
    counts: dict[str, int] = {}
    for value in raw:
        canonical = json.dumps(value)
        shown.setdefault(canonical, value)
        counts[canonical] = counts.get(canonical, 0) + 1
    findings = [
        Finding(DUPLICATE_REFERENCE, f"{key} {shown[canonical]!r} appears {count} times")
        for canonical, count in counts.items()
        if count > 1
    ]
    return _decide(name, file, findings)


def _model_fields(model: Json) -> dict[str, frozenset[str]] | None:
    if not isinstance(model, dict):
        return None
    result: dict[str, frozenset[str]] = {}
    for entity, names in model.items():
        if not isinstance(names, list) or not all(isinstance(item, str) for item in names):
            return None
        result[str(entity)] = frozenset(names)
    return result


def validate_fields(file: Path, model: Path, entity_key: str = "entity", field_key: str = "field") -> Verdict:
    """Require every object carrying ``entity_key`` and ``field_key`` to name an entity and field of ``model``.

    The model file is one JSON object mapping each entity to the list of its field names.
    """
    name = "fields"
    model_doc, unreadable, invalid = _load(model, "model")
    if unreadable or invalid:
        return _not_verified(name, file, unreadable or invalid or "")
    known = _model_fields(model_doc)
    if known is None:
        reason = f"model {str(model)!r} is not a JSON object mapping each entity to a list of field names"
        return _not_verified(name, file, reason)
    document, unreadable, invalid = _load(file, "report file")
    if unreadable:
        return _not_verified(name, file, unreadable)
    if invalid:
        return Verdict(name, str(file), FAILED, findings=(Finding(UNKNOWN_FIELD, invalid),))
    references = [
        (item[entity_key], item[field_key])
        for item in _objects(document)
        if isinstance(item.get(entity_key), str) and isinstance(item.get(field_key), str)
    ]
    if not references:
        reason = f"no object carries both {entity_key!r} and {field_key!r}: there is nothing to check"
        return _not_verified(name, file, reason)
    findings: list[Finding] = []
    for entity, column in dict.fromkeys(references):
        if entity not in known:
            findings.append(Finding(UNKNOWN_ENTITY, f"entity {entity!r} is not in the model"))
        elif column not in known[entity]:
            findings.append(Finding(UNKNOWN_FIELD, f"field {column!r} does not exist in entity {entity!r}"))
    return _decide(name, file, findings)


def _drop(node: Json, ignore: frozenset[str]) -> Json:
    if isinstance(node, dict):
        return {key: _drop(value, ignore) for key, value in node.items() if key not in ignore}
    if isinstance(node, list):
        return [_drop(value, ignore) for value in node]
    return node


def _both_nan(left: Json, right: Json) -> bool:
    """``NaN`` never equals itself, but two files holding ``NaN`` at one path hold the same document."""
    return isinstance(left, float) and isinstance(right, float) and left != left and right != right  # noqa: PLR0124


def _differences(left: Json, right: Json, path: tuple[str | int, ...]) -> Iterator[str]:
    where = _pointer(path) or "/"
    if isinstance(left, dict) and isinstance(right, dict):
        for key in left.keys() - right.keys():
            yield f"{_pointer((*path, key))}: only in the file"
        for key in right.keys() - left.keys():
            yield f"{_pointer((*path, key))}: only in the other file"
        for key in left.keys() & right.keys():
            yield from _differences(left[key], right[key], (*path, key))
    elif isinstance(left, list) and isinstance(right, list):
        if len(left) != len(right):
            yield f"{where}: lists differ in length ({len(left)} against {len(right)})"
        for index, (one, other) in enumerate(zip(left, right, strict=False)):
            yield from _differences(one, other, (*path, index))
    elif type(left) is not type(right) or (left != right and not _both_nan(left, right)):
        yield f"{where}: {json.dumps(left)} against {json.dumps(right)}"


def validate_parity(file: Path, other: Path, ignore: Iterable[str] = ()) -> Verdict:
    """Require ``file`` and ``other`` to hold the same document once the ``ignore`` keys are dropped at any depth."""
    name = "parity"
    document, unreadable, invalid = _load(file, "report file")
    if unreadable:
        return _not_verified(name, file, unreadable)
    if invalid:
        return Verdict(name, str(file), FAILED, findings=(Finding(PARITY, invalid),))
    counterpart, unreadable, invalid = _load(other, "counterpart file")
    if unreadable or invalid:
        return _not_verified(name, file, unreadable or invalid or "")
    skipped = frozenset(ignore)
    found = sorted(_differences(_drop(document, skipped), _drop(counterpart, skipped), ()))
    findings = [Finding(PARITY, message) for message in found[:_MAX_DIFFERENCES]]
    if len(found) > _MAX_DIFFERENCES:
        findings.append(Finding(PARITY, f"{len(found) - _MAX_DIFFERENCES} more differences not shown"))
    return _decide(name, file, findings)
