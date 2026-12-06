"""The newcomer tutorial path stays whole: five ordered pages, each linking the next, every link resolving."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.docs

DOCS = Path(__file__).resolve().parents[2] / "docs"
TUTORIALS = DOCS / "tutorials"
PATH = (
    "python-tooling.md",
    "databricks-connect.md",
    "bundles-from-python.md",
    "repository-layout.md",
    "tasks-to-jobs.md",
)
LINK = re.compile(r"\]\(([^)#\s]+)(?:#[^)]*)?\)")
NEXT = re.compile(r"^Next: .*\]\(([^)]+)\)", re.MULTILINE)


def _local_links(text: str) -> list[str]:
    return [target for target in LINK.findall(text) if "://" not in target]


def test_index_lists_the_five_pages_in_order() -> None:
    index = (TUTORIALS / "index.md").read_text(encoding="utf-8")
    listed = [target for target in _local_links(index) if target in PATH]
    assert listed == list(PATH)


def test_docs_index_lists_the_tutorials_home() -> None:
    assert "](tutorials/index.md)" in (DOCS / "index.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("position", range(len(PATH)))
def test_each_page_ends_by_linking_the_next(position: int) -> None:
    text = (TUTORIALS / PATH[position]).read_text(encoding="utf-8")
    found = NEXT.findall(text)
    assert len(found) == 1, f"{PATH[position]} needs exactly one 'Next:' line"
    expected = PATH[position + 1] if position + 1 < len(PATH) else "../how-to/index.md"
    assert found[0] == expected
    assert text.rstrip().splitlines()[-1].startswith("Next: ")


@pytest.mark.parametrize("name", ["index.md", *PATH])
def test_every_relative_link_resolves(name: str) -> None:
    page = TUTORIALS / name
    targets = _local_links(page.read_text(encoding="utf-8"))
    missing = [target for target in targets if not (page.parent / target).exists()]
    assert missing == []
