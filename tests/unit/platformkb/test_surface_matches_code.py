"""The manifest and the code agree: every system table and REST path literal is listed, and nothing else is."""

from __future__ import annotations

import re
from pathlib import Path

import bricksmith
from bricksmith.platformkb.surface import library_surface

_TABLE = re.compile(
    r"\bsystem\.(?:access|billing|compute|lakeflow|marketplace|query|serving|storage|information_schema)\.[a-z_]+\b"
)
_PATH = re.compile(r"/api/\d+\.\d+/[a-z][a-z0-9_-]*(?:/[a-z][a-z0-9_-]*)*")
_SOURCE = Path(bricksmith.__file__).parent


def _literals(pattern: re.Pattern[str]) -> set[str]:
    return {found for path in _SOURCE.rglob("*.py") for found in pattern.findall(path.read_text(encoding="utf-8"))}


def _ids(kind: str) -> set[str]:
    return {item.id for item in library_surface() if item.kind == kind}


def test_every_system_table_literal_is_in_the_manifest_and_back() -> None:
    assert _literals(_TABLE) == _ids("system-table")


def test_every_rest_path_literal_is_in_the_manifest_and_back() -> None:
    assert _literals(_PATH) == _ids("rest-path")


def test_every_sdk_method_is_still_called() -> None:
    text = "\n".join(path.read_text(encoding="utf-8") for path in _SOURCE.rglob("*.py"))
    assert [item.id for item in library_surface() if item.kind == "sdk-method" and item.id not in text] == []


def test_every_user_module_exists() -> None:
    missing = [
        f"{item.id}: {module}"
        for item in library_surface()
        for module in item.used_by
        if not (
            (_SOURCE.parent / Path(*module.split(".")).with_suffix(".py")).is_file()
            or (_SOURCE.parent / Path(*module.split(".")) / "__init__.py").is_file()
        )
    ]
    assert missing == []
