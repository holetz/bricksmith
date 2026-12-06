"""Every outbound HTTP call under ``src/bricksmith`` goes through the one non-following opener."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import bricksmith

FORBIDDEN = {"urlopen", "build_opener", "HTTPRedirectHandler", "install_opener"}
CONNECTIONS = {"HTTPConnection", "HTTPSConnection"}


def find_offenders(source: str) -> list[str]:
    """Name every way ``source`` could reach the network without the shared opener."""
    found = []
    for node in ast.walk(ast.parse(source)):
        line = getattr(node, "lineno", 0)
        if isinstance(node, ast.ImportFrom) and node.module in {"urllib.request", "http.client"}:
            found += [f"{line} from {node.module} import {alias.name}" for alias in node.names if alias.name == "*"]
        if isinstance(node, ast.Import):
            found += [f"{line} import {alias.name}" for alias in node.names if alias.name == "http.client"]
        name = (
            node.attr
            if isinstance(node, ast.Attribute)
            else node.id
            if isinstance(node, ast.Name)
            else node.name
            if isinstance(node, ast.alias)
            else ""
        )
        if name in FORBIDDEN or name in CONNECTIONS:
            found.append(f"{line} {name}")
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "getattr"
            and any(isinstance(arg, ast.Constant) and arg.value in FORBIDDEN | CONNECTIONS for arg in node.args)
        ):
            found.append(f"{line} {node.func.id} of a forbidden name")
    return found


def test_only_the_shared_module_builds_an_opener_or_calls_urlopen() -> None:
    package = Path(bricksmith.__file__).parent
    offenders = []
    for source in sorted(package.rglob("*.py")):
        if source == package / "_http.py":
            continue
        offenders += [
            f"{source.relative_to(package)}:{hit}" for hit in find_offenders(source.read_text(encoding="utf-8"))
        ]
    assert offenders == []


@pytest.mark.parametrize(
    "snippet",
    [
        "from urllib.request import *\nurlopen('x')",
        "import urllib.request\ngetattr(urllib.request, 'urlopen')('x')",
        "import urllib.request\nurllib.request.urlopen('x')",
        "from urllib.request import urlopen",
        "from urllib.request import build_opener",
        "import http.client",
        "from http.client import HTTPSConnection",
        "from http.client import *",
        "import http\nhttp.client.HTTPConnection('h')",
    ],
)
def test_the_guard_flags_every_bypass(snippet: str) -> None:
    assert find_offenders(snippet) != []


def test_the_guard_accepts_the_shared_opener() -> None:
    assert find_offenders("from bricksmith._http import OPENER\nOPENER.open('x')") == []


def test_the_shared_opener_has_no_redirect_following_handler() -> None:
    from bricksmith._http import OPENER, NoRedirect  # noqa: PLC0415

    assert any(isinstance(handler, NoRedirect) for handler in getattr(OPENER, "handlers", []))


def test_root_import_does_not_load_the_shared_opener() -> None:
    import subprocess  # noqa: PLC0415
    import sys  # noqa: PLC0415

    code = "import sys, bricksmith; print('bricksmith._http' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"
