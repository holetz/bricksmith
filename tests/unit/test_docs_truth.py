"""The front page and the project manual describe the code that exists."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

pytestmark = pytest.mark.docs

ROOT = Path(__file__).resolve().parents[2]
README = ROOT / "README.md"
MANUAL = ROOT / "docs" / "project" / "spec-workflow.md"
SPECIFICATIONS = ROOT / "docs" / "project" / "specifications.md"
PLANNED = re.compile(r"(?:planned|planning)\b", re.IGNORECASE)
CODE_SPAN = re.compile(r"`([^`\s]+)`")


def _packages() -> list[str]:
    root = ROOT / "src" / "bricksmith"
    return sorted(p.name for p in root.iterdir() if p.is_dir() and (p / "__init__.py").exists())


def _extras() -> list[str]:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return sorted(data["project"]["optional-dependencies"])


def test_module_map_names_every_package() -> None:
    """Every package under ``src/bricksmith`` appears in the module map; no allow-list."""
    text = MANUAL.read_text(encoding="utf-8")
    missing = [name for name in _packages() if f"`{name}/`" not in text]
    assert not missing, f"packages missing from the module map: {missing}"


def test_module_map_names_only_existing_packages() -> None:
    """Every ``name/`` in the module map is a package that exists."""
    text = MANUAL.read_text(encoding="utf-8")
    start = text.index("**Module map**")
    end = text.index("**Project layout**")
    named = {m.group(1) for m in re.finditer(r"`(\w+)/`", text[start:end])}
    assert named <= set(_packages()), sorted(named - set(_packages()))


def test_extras_paragraph_lists_every_extra() -> None:
    """Every key of ``[project.optional-dependencies]`` appears in the manual's extras text."""
    text = MANUAL.read_text(encoding="utf-8")
    missing = [name for name in _extras() if f"`{name}`" not in text]
    assert not missing, f"extras missing from the manual: {missing}"


def test_readme_does_not_call_an_existing_path_planned() -> None:
    """No README sentence calls a path that exists in the tree planned."""
    text = README.read_text(encoding="utf-8")
    offenders = [
        (span, line.strip())
        for line in text.splitlines()
        if PLANNED.search(line)
        for span in CODE_SPAN.findall(line)
        if "/" in span and (ROOT / span.rstrip("/")).exists()
    ]
    assert not offenders, offenders


def test_readme_layout_paths_exist() -> None:
    """Every top-level path in the README layout block exists."""
    text = README.read_text(encoding="utf-8")
    block = text.split("## Layout", 1)[1].split("```")[1]
    paths = [line.split()[0] for line in block.splitlines() if line.strip()]
    missing = [p for p in paths if not (ROOT / p).exists()]
    assert not missing, missing


def test_readme_status_is_not_both_planning_and_released() -> None:
    """The status line never says both "planning" and "released"."""
    status = next(line for line in README.read_text(encoding="utf-8").splitlines() if "**Status:**" in line)
    block = status.lower()
    assert not ("planning" in block and "released" in block)
    assert "planning" not in block


@pytest.mark.parametrize("page", [MANUAL, SPECIFICATIONS])
def test_pages_do_not_claim_development_is_paused(page: Path) -> None:
    """Neither manual page says product development is paused."""
    assert "remains paused" not in page.read_text(encoding="utf-8")
