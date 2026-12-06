"""The task declaration: one validated record and one documented read API.

Standard library only. The same validation serves a task class at import time and static
discovery, so a declaration means the same thing whether the module is imported or only parsed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

from bricksmith.errors import ValidationError

if TYPE_CHECKING:
    from collections.abc import Mapping

type VariantValue = str | int | float | bool

DATA = "data"
EXTERNAL = "external"
TEMPORAL = "temporal"
#: The declared behaviors of a task under an execution slice.
SLICEABLE = "sliceable"
COMBINES_PARTITIONS = "combines-partitions"
NOT_APPLICABLE = "not-applicable"
SLICE_MODES = (SLICEABLE, COMBINES_PARTITIONS, NOT_APPLICABLE)
#: Context read methods understood by static inference, and the dependency kind each one yields.
READ_METHODS: dict[str, str] = {"read": DATA, "read_external": EXTERNAL, "read_state": TEMPORAL}
#: The declaration attributes every task class accepts, merged along its inheritance chain.
FIELDS = (
    "name",
    "outputs",
    "reads",
    "external",
    "state",
    "variants",
    "enabled",
    "static",
    "after",
    "ops",
    "external_sinks",
    "protected",
    "operations",
    "slice_mode",
)

PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_VARIANT_TEXT = re.compile(r"[A-Za-z0-9_.\-]+")
_MAX_REFERENCE_PARTS = 3
_WORD_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


class TaskReads(Protocol):
    """The read API a task context offers; literal calls to it are inferred as dependencies."""

    def read(self, name: str) -> object:
        """Read an output produced by another task of the project."""
        ...

    def read_external(self, name: str) -> object:
        """Read a resource the project does not produce."""
        ...

    def read_state(self, name: str) -> object:
        """Read an earlier window or version of an output (possibly the task's own)."""
        ...


@dataclass(frozen=True)
class TaskDeclaration:
    """What a task declares about itself; location and inferred reads are added by discovery."""

    kind: str
    name: str
    outputs: tuple[str, ...]
    reads: tuple[str, ...] = ()
    external: tuple[str, ...] = ()
    state: tuple[str, ...] = ()
    variants: tuple[Mapping[str, VariantValue], ...] = ()
    enabled: bool = True
    static: bool = False
    after: tuple[str, ...] = ()
    ops: Mapping[str, object] = field(default_factory=dict)
    external_sinks: tuple[str, ...] = ()
    protected: bool = False
    operations: tuple[str, ...] = ()
    slice_mode: str = ""
    options: Mapping[str, object] = field(default_factory=dict)


def _fail(message: str) -> ValidationError:
    return ValidationError(message)


def _identifier(value: object, what: str, *, placeholders: bool = False) -> str:
    if isinstance(value, str):
        plain = PLACEHOLDER.sub("x", value) if placeholders else value
        if _IDENTIFIER.fullmatch(plain):
            return value
    msg = f"{what} {value!r} is not a valid identifier"
    raise _fail(msg)


def _strings(value: object, what: str) -> tuple[str, ...]:
    items = (value,) if isinstance(value, str) else value
    if not isinstance(items, (list, tuple)) or not all(isinstance(item, str) and item for item in items):
        msg = f"{what} must be a string or a list of non-empty strings, got {value!r}"
        raise _fail(msg)
    if len(set(items)) != len(items):
        msg = f"{what} repeats a name: {list(items)!r}"
        raise _fail(msg)
    return tuple(items)


def _references(value: object, what: str) -> tuple[str, ...]:
    items = _strings(value, what)
    for item in items:
        parts = item.split(".")
        if len(parts) > _MAX_REFERENCE_PARTS:
            msg = f"{what} {item!r} must be 'name', 'schema.name' or 'catalog.schema.name'"
            raise _fail(msg)
        for part in parts:
            _identifier(part, f"{what} part of {item!r}", placeholders=True)
    return items


def _variants(value: object) -> tuple[Mapping[str, VariantValue], ...]:
    if not isinstance(value, (list, tuple)):
        msg = f"variants must be a list of mappings, got {value!r}"
        raise _fail(msg)
    seen: set[str] = set()
    result: list[Mapping[str, VariantValue]] = []
    for item in value:
        if not isinstance(item, dict) or not item:
            msg = f"variant {item!r} must be a non-empty mapping"
            raise _fail(msg)
        checked: dict[str, VariantValue] = {}
        for key, raw in sorted(item.items(), key=lambda pair: str(pair[0])):
            _identifier(key, "variant parameter")
            if not isinstance(raw, (str, int, float, bool)) or (
                isinstance(raw, str) and not _VARIANT_TEXT.fullmatch(raw)
            ):
                msg = f"variant value {key}={raw!r} must be a number, a boolean or text matching [A-Za-z0-9_.-]+"
                raise _fail(msg)
            checked[key] = raw
        key = variant_key(checked)
        if key in seen:
            msg = f"variant {key!r} is declared twice"
            raise _fail(msg)
        seen.add(key)
        result.append(checked)
    return tuple(result)


def _json_value(value: object, what: str) -> object:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (list, tuple)):
        return [_json_value(item, what) for item in value]
    if isinstance(value, dict) and all(isinstance(key, str) for key in value):
        return {str(key): _json_value(item, what) for key, item in sorted(value.items())}
    msg = f"{what} holds a value that is not plain JSON data: {value!r}"
    raise _fail(msg)


def _flag(value: object, what: str) -> bool:
    if not isinstance(value, bool):
        msg = f"{what} must be True or False, got {value!r}"
        raise _fail(msg)
    return value


def _slice_mode(value: object) -> str:
    if value is None:
        return ""
    if value not in SLICE_MODES:
        msg = f"slice_mode must be one of {', '.join(SLICE_MODES)}, got {value!r}"
        raise _fail(msg)
    return str(value)


def variant_key(variant: Mapping[str, VariantValue]) -> str:
    """Return the stable text of a parameter variant, for example ``region=north,window=7``."""
    return ",".join(f"{key}={variant[key]}" for key in sorted(variant))


def snake_case(name: str) -> str:
    """Return ``name`` in snake case: ``BuildFeatures`` -> ``build_features``, ``HTTPLoad`` -> ``http_load``."""
    return _WORD_BOUNDARY.sub("_", name).lower()


def plain_mapping(value: object, what: str) -> Mapping[str, object]:
    """Return ``value`` as plain JSON data with sorted keys; anything else is refused."""
    checked = _json_value(value, what)
    if not isinstance(checked, dict):
        msg = f"{what} must be a mapping, got {value!r}"
        raise _fail(msg)
    return checked


def make_declaration(
    kind: str, default_name: str, values: Mapping[str, object], options: Mapping[str, object] | None = None
) -> TaskDeclaration:
    """Validate raw declaration values (live class attributes or parsed literals) into a record.

    ``kind`` is derived from the nearest built-in base and ``options`` are what that base
    translated from its own typed attributes. ``name`` defaults to ``default_name`` and
    ``outputs`` to the task name; a base that declares no outputs sets ``outputs = ()``.
    """
    unknown = sorted(set(values) - set(FIELDS))
    if unknown:
        msg = f"unknown task declaration fields: {', '.join(unknown)}"
        raise _fail(msg)
    name = _identifier(values.get("name") or default_name, "task name")
    raw_outputs = values.get("outputs")
    outputs = (name,) if raw_outputs is None else _strings(raw_outputs, "outputs")
    for output in outputs:
        _identifier(output, "output name", placeholders=True)
    return TaskDeclaration(
        kind=_identifier(kind, "task kind"),
        name=name,
        outputs=outputs,
        reads=_references(values.get("reads", ()), "reads"),
        external=_strings(values.get("external", ()), "external"),
        state=_references(values.get("state", ()), "state"),
        variants=_variants(values.get("variants", ())),
        enabled=_flag(values.get("enabled", True), "enabled"),
        static=_flag(values.get("static", False), "static"),
        after=_strings(values.get("after", ()), "after"),
        ops=plain_mapping(values.get("ops") or {}, "ops"),
        external_sinks=_strings(values.get("external_sinks", ()), "external_sinks"),
        protected=_flag(values.get("protected", False), "protected"),
        operations=_strings(values.get("operations", ()), "operations"),
        slice_mode=_slice_mode(values.get("slice_mode")),
        options=plain_mapping(options or {}, "options"),
    )
