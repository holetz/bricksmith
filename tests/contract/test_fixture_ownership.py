"""Fixtures have one owner: the library under ``tests/fixtures/``, or the single module that defines them."""

from __future__ import annotations

import ast
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1]
LIBRARY = TESTS / "fixtures"


def _is_fixture(node: ast.AST) -> bool:
    if isinstance(node, ast.Call):
        return _is_fixture(node.func)
    if isinstance(node, ast.Name):
        return node.id == "fixture"
    return isinstance(node, ast.Attribute) and node.attr == "fixture"


def _fixtures(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(map(_is_fixture, node.decorator_list))
    }


def _outside_library() -> dict[Path, set[str]]:
    return {
        path: names
        for path in sorted(TESTS.rglob("*.py"))
        if not path.is_relative_to(LIBRARY) and (names := _fixtures(path))
    }


def test_no_fixture_name_is_defined_in_two_modules() -> None:
    owners: dict[str, list[str]] = {}
    for path, names in _outside_library().items():
        for name in names:
            owners.setdefault(name, []).append(path.relative_to(TESTS).as_posix())
    assert {name: paths for name, paths in owners.items() if len(paths) > 1} == {}


def test_conftests_hold_no_fixtures() -> None:
    fat = {
        path.relative_to(TESTS).as_posix(): sorted(names)
        for path, names in _outside_library().items()
        if path.name == "conftest.py"
    }
    assert fat == {}
