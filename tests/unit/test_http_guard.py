"""Every outbound HTTP call under ``src/bricksmith`` goes through the one non-following opener."""

from __future__ import annotations

import ast
from pathlib import Path

import bricksmith

FORBIDDEN = {"urlopen", "build_opener", "HTTPRedirectHandler", "install_opener"}


def test_only_the_shared_module_builds_an_opener_or_calls_urlopen() -> None:
    package = Path(bricksmith.__file__).parent
    offenders = []
    for source in sorted(package.rglob("*.py")):
        if source == package / "_http.py":
            continue
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            name = node.attr if isinstance(node, ast.Attribute) else node.name if isinstance(node, ast.alias) else ""
            if name in FORBIDDEN:
                offenders.append(f"{source.relative_to(package)}:{getattr(node, 'lineno', 0)} {name}")
    assert offenders == []


def test_the_shared_opener_has_no_redirect_following_handler() -> None:
    from bricksmith._http import OPENER, NoRedirect  # noqa: PLC0415

    assert any(isinstance(handler, NoRedirect) for handler in getattr(OPENER, "handlers", []))


def test_root_import_does_not_load_the_shared_opener() -> None:
    import subprocess  # noqa: PLC0415
    import sys  # noqa: PLC0415

    code = "import sys, bricksmith; print('bricksmith._http' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"
