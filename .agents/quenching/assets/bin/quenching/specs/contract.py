"""The management data contract — `management/v1` — and the stdlib validator for its subset.

The contract is the JSON Schema shipped at `assets/specs/management/v1/schema.json`. It describes
the payloads `cq specs list`/`status --json --contract`, the MCP read tools and the portal API
already emit, plus the envelope (`schema`, `version`, `kind`) that names the shape. It is additive
within v1: removing or renaming a field, or making an optional one required, is `management/v2`.

The validator implements exactly the keywords the schema uses (`KEYWORDS`), so it never approves
in silence what it does not understand — the tests fail if the schema grows a keyword outside it."""
from __future__ import annotations

import json
import os

from quenching.specs.schema import ASSET_DIR

DEFAULT = "management/v1"
CONTRACTS = (DEFAULT,)
KEYWORDS = frozenset({"type", "enum", "const", "required", "properties",
                      "additionalProperties", "items", "$ref"})
ANNOTATIONS = frozenset({"$schema", "$id", "$defs", "title", "description", "x-version"})
_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}
_MEMO: dict[str, dict] = {}


def schema_path(contract: str = DEFAULT) -> str:
    return os.path.join(ASSET_DIR, *contract.split("/"), "schema.json")


def load_contract(contract: str = DEFAULT) -> dict:
    """The parsed schema of one contract, once per process. Raises `ValueError` for an unknown one."""
    if contract not in CONTRACTS:
        raise ValueError(f"unknown contract: {contract}")
    hit = _MEMO.get(contract)
    if hit is None:
        with open(schema_path(contract), encoding="utf-8") as fh:
            hit = _MEMO[contract] = json.load(fh)
    return hit


def envelope(payload: dict, kind: str, contract: str = DEFAULT) -> dict:
    """A new dict: `schema`, `version` and `kind` first, then every key of `payload` untouched.
    Refuses (`ValueError`) a payload that already carries one of the three keys."""
    clash = sorted({"schema", "version", "kind"} & set(payload))
    if clash:
        raise ValueError(f"payload already carries {', '.join(clash)}")
    return {"schema": contract, "version": load_contract(contract)["x-version"], "kind": kind,
            **payload}


def _is_type(value, name: str) -> bool:
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return isinstance(value, _TYPES[name])


def _check(value, node: dict, root: dict, where: str, errors: list[str]) -> None:
    if "$ref" in node:
        ref = node["$ref"]
        if not ref.startswith("#/$defs/"):
            raise ValueError(f"unsupported $ref: {ref}")
        _check(value, root["$defs"][ref[len("#/$defs/"):]], root, where, errors)
    if "type" in node:
        names = node["type"] if isinstance(node["type"], list) else [node["type"]]
        if not any(_is_type(value, n) for n in names):
            errors.append(f"{where}: expected {' or '.join(names)}, got {type(value).__name__}")
            return
    if "const" in node and value != node["const"]:
        errors.append(f"{where}: expected {node['const']!r}, got {value!r}")
    if "enum" in node and value not in node["enum"]:
        errors.append(f"{where}: {value!r} is not one of {node['enum']!r}")
    if isinstance(value, dict):
        for key in node.get("required", []):
            if key not in value:
                errors.append(f"{where}: missing required `{key}`")
        props = node.get("properties", {})
        for key, item in value.items():
            if key in props:
                _check(item, props[key], root, f"{where}.{key}", errors)
            elif node.get("additionalProperties", True) is False:
                errors.append(f"{where}: unexpected `{key}`")
    if isinstance(value, list) and "items" in node:
        for i, item in enumerate(value):
            _check(item, node["items"], root, f"{where}[{i}]", errors)


def validate(payload, kind: str | None = None, contract: str = DEFAULT) -> list[str]:
    """The contract violations of one payload, empty when it conforms. `kind` names a `$defs`
    entity (`specRow`, `person`, …); absent, the payload's own `kind` picks it, and an envelope
    whose kind has no definition is checked against the envelope alone."""
    root = load_contract(contract)
    errors: list[str] = []
    if kind is None:
        _check(payload, root, root, "$", errors)
        node = None if errors else root["$defs"].get(payload["kind"])
    else:
        node = root["$defs"].get(kind)
        if node is None:
            return [f"$: no entity `{kind}` in {contract}"]
    if node is not None:
        _check(payload, node, root, "$", errors)
    return errors


def unknown_keywords(contract: str = DEFAULT) -> set[str]:
    """Every keyword the schema uses that the validator does not implement — expected empty."""
    found: set[str] = set()

    def walk(node) -> None:
        if isinstance(node, dict):
            found.update(k for k in node if k not in KEYWORDS | ANNOTATIONS)
            for key, child in node.items():
                if key in ("properties", "$defs"):
                    for sub in child.values():
                        walk(sub)
                elif key in ("items", "additionalProperties"):
                    walk(child)

    walk(load_contract(contract))
    return found
