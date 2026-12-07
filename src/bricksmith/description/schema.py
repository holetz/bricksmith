"""The published JSON Schema of the neutral project description (the how-to page embeds it verbatim)."""

from __future__ import annotations

import copy

from bricksmith.description.model import EDGE_KINDS, FORMAT, ORIGINS, SUPPORTED_VERSIONS

_TEXT = {"type": "string", "minLength": 1}
_TEXTS = {"type": "array", "items": _TEXT}
_NULLABLE_TEXT = {"type": ["string", "null"], "minLength": 1}

_SCHEMA: dict[str, object] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "bricksmith project description",
    "description": (
        "A project's tasks, logical outputs, edges and jobs, independent of the engine that runs them. "
        "Cross-references (producers, consumers, job tasks) must name tasks of the same document. "
        "A task's history, path and line are keys of version 2 only; the loader refuses it in a version 1 document."
    ),
    "type": "object",
    "additionalProperties": False,
    "required": ["format", "version", "tasks", "outputs", "edges"],
    "properties": {
        "format": {"const": FORMAT},
        "version": {"enum": list(SUPPORTED_VERSIONS)},
        "tasks": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "name", "kind", "outputs"],
                "properties": {
                    "id": _TEXT,
                    "name": _TEXT,
                    "kind": _TEXT,
                    "outputs": _TEXTS,
                    "enabled": {"type": "boolean", "default": True},
                    "scope": _NULLABLE_TEXT,
                    "duration_seconds": {"type": ["number", "null"], "minimum": 0},
                    "path": _NULLABLE_TEXT,
                    "line": {"type": ["integer", "null"], "minimum": 1},
                    "history": {
                        "description": "Seconds of the task's successful runs, most recent first. Version 2 only.",
                        "type": "array",
                        "items": {"type": "number", "minimum": 0},
                    },
                },
            },
        },
        "outputs": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "physical", "producers"],
                "properties": {
                    "name": _TEXT,
                    "physical": _TEXT,
                    "producers": _TEXTS,
                    "columns": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["name", "type"],
                            "properties": {"name": _TEXT, "type": {"type": "string"}, "comment": {"type": "string"}},
                        },
                    },
                },
            },
        },
        "edges": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["consumer", "producer", "target", "reference", "kind", "origin"],
                "properties": {
                    "consumer": _TEXT,
                    "producer": _NULLABLE_TEXT,
                    "target": _NULLABLE_TEXT,
                    "reference": _TEXT,
                    "kind": {"enum": list(EDGE_KINDS)},
                    "origin": {"enum": list(ORIGINS)},
                },
            },
        },
        "jobs": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["key", "name", "tasks"],
                "properties": {"key": _TEXT, "name": _TEXT, "tasks": _TEXTS},
            },
        },
    },
}


def description_schema() -> dict[str, object]:
    """Return a copy of the JSON Schema of the current version; it accepts every supported version's shape."""
    return copy.deepcopy(_SCHEMA)
