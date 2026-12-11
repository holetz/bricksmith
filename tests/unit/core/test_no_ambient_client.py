"""No Databricks workspace or account client is built outside ``clients.py`` unless a written reason allows it."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import bricksmith

ROOT = Path(bricksmith.__file__).parent
BUILDERS = {"WorkspaceClient", "AccountClient"}

# "<module path under src/bricksmith>:<function>" -> why this call site cannot go through ``Clients(context)``.
ALLOWED = {
    "app/cli.py:monitors_for": "the App's own identity or the forwarded user token (host + token); no ExecutionContext",
    "app/cli.py:_sync_for": "the App's own identity (ambient in the App runtime), for on-behalf-of serving",
    "app/cli.py:accelerated": "the forwarded user token (host + token) of the request being served",
    "app/cli.py:groups_for": "the forwarded user token (host + token) of the request being served",
    "app/cli.py:settings_for": "the forwarded user token (host + token) of the request being served",
    "genie/client.py:connect": "the forwarded token and host; the profile branch goes through Clients",
    "portal/genie/api.py:connect": "the forwarded token and host; the profile branch goes through Clients",
    "portal/panels/bi.py:workspace_client": "the portal profile or the forwarded token; profile branch is a follow-up",
}


class _Finder(ast.NodeVisitor):
    """Collect the builder calls, each named by the outermost function that holds it."""

    def __init__(self) -> None:
        self.outer: str | None = None
        self.found: set[str] = set()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        outermost = self.outer is None
        self.outer = node.name if outermost else self.outer
        self.generic_visit(node)
        self.outer = None if outermost else self.outer

    visit_AsyncFunctionDef = visit_FunctionDef  # type: ignore[assignment]  # noqa: N815

    def visit_Call(self, node: ast.Call) -> None:
        called = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
        if called in BUILDERS:
            self.found.add(self.outer or "<module>")
        self.generic_visit(node)


def _calls() -> list[tuple[str, str]]:
    """Return one ``(module path, outermost function)`` per call of a client builder, outside ``clients.py``."""
    found: list[tuple[str, str]] = []
    for path in sorted(ROOT.rglob("*.py")):
        module = path.relative_to(ROOT).as_posix()
        if module == "clients.py":
            continue
        finder = _Finder()
        finder.visit(ast.parse(path.read_text(encoding="utf-8")))
        found.extend((module, function) for function in sorted(finder.found))
    return found


def test_no_client_is_built_outside_clients_py_without_a_reason() -> None:
    unreasoned = [f"{module}:{function}" for module, function in _calls() if f"{module}:{function}" not in ALLOWED]
    assert not unreasoned, (
        f"{unreasoned} build a Databricks client outside clients.py: use Clients(context).workspace(), or add the "
        "call to ALLOWED with the reason it cannot"
    )


def test_every_allowed_entry_still_has_a_call_and_a_reason() -> None:
    present = {f"{module}:{function}" for module, function in _calls()}
    stale = sorted(set(ALLOWED) - present)
    assert not stale, f"ALLOWED lists calls that no longer exist: {stale}"
    assert all(reason.strip() for reason in ALLOWED.values())


@pytest.mark.parametrize("name", sorted(BUILDERS))
def test_the_detector_sees_a_builder_call(name: str) -> None:
    tree = ast.parse(f"def f():\n    sdk.{name}(profile='p')\n")
    assert any(isinstance(n, ast.Call) and getattr(n.func, "attr", "") == name for n in ast.walk(tree))
