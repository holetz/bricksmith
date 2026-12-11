"""No module outside ``billing/`` spells a billing or lakeflow system table: the constants are the only source."""

from __future__ import annotations

import ast
from pathlib import Path

from bricksmith.billing import tables

SRC = Path(__file__).resolve().parents[3] / "src" / "bricksmith"
PREFIXES = ("system.billing.", "system.lakeflow.")
_DOCUMENTED = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)


def _docstrings(tree: ast.AST) -> set[int]:
    """Return the ``id`` of every string node that is a module, class or function docstring."""
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, _DOCUMENTED) and node.body:
            first = node.body[0]
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                found.add(id(first.value))
    return found


def literals(source: str) -> list[tuple[int, str]]:
    """Return the ``(line, text)`` of each string literal in ``source`` that is code, not a docstring or a comment."""
    tree = ast.parse(source)
    skipped = _docstrings(tree)
    return [
        (node.lineno, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skipped
    ]


def offenders(root: Path) -> list[str]:
    """Return ``path:line`` of every code literal under ``root`` outside ``billing/`` naming a billing table."""
    found: list[str] = []
    for path in sorted(root.rglob("*.py")):
        if "billing" in path.relative_to(root).parts[:1]:
            continue
        found.extend(
            f"{path.relative_to(root)}:{line}"
            for line, text in literals(path.read_text(encoding="utf-8"))
            if any(prefix in text for prefix in PREFIXES)
        )
    return found


def test_the_table_names_are_spelled_only_in_the_billing_module() -> None:
    assert offenders(SRC) == []


def test_the_module_does_spell_them() -> None:
    names = [tables.USAGE, tables.LIST_PRICES, tables.ATTRIBUTED_COST, tables.JOBS, tables.JOB_RUN_TIMELINE]
    assert all(name.startswith(PREFIXES) for name in names)


def test_a_docstring_and_a_comment_are_not_literals_but_code_is() -> None:
    source = (
        '"""Reads system.billing.usage."""\n'
        "# the table system.lakeflow.jobs\n"
        "def f() -> str:\n"
        '    """Also system.billing.list_prices."""\n'
        '    return "FROM system.billing.usage"\n'
    )
    assert literals(source) == [(5, "FROM system.billing.usage")]


def test_an_offending_literal_is_reported_with_its_line(tmp_path: Path) -> None:
    (tmp_path / "billing").mkdir()
    (tmp_path / "billing" / "own.py").write_text('NAME = "system.billing.usage"\n', encoding="utf-8")
    (tmp_path / "other.py").write_text('"""doc"""\nSQL = "SELECT 1 FROM system.lakeflow.jobs"\n', encoding="utf-8")
    assert offenders(tmp_path) == ["other.py:2"]
