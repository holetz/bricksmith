"""The newcomer tutorial path stays whole: five ordered pages, each linking the next, every link resolving."""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest

from bricksmith.cli.main import build_parser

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


@pytest.mark.parametrize("name", ["index.md", "quickstart.md", *PATH])
def test_every_relative_link_resolves(name: str) -> None:
    page = TUTORIALS / name
    targets = _local_links(page.read_text(encoding="utf-8"))
    missing = [target for target in targets if not (page.parent / target).exists()]
    assert missing == []


def test_index_links_the_quickstart() -> None:
    assert "](quickstart.md)" in (TUTORIALS / "index.md").read_text(encoding="utf-8")


def test_every_bricksmith_command_of_the_quickstart_resolves_in_the_real_parser() -> None:
    text = (TUTORIALS / "quickstart.md").read_text(encoding="utf-8")
    commands = [
        line.removeprefix("uv run ")
        for block in re.findall(r"```bash\n(.*?)```", text, flags=re.DOTALL)
        for line in block.splitlines()
        if line.startswith("uv run bricksmith")
    ]
    assert len(commands) >= 7
    parser = build_parser()
    for command in commands:
        argv = shlex.split(command)[1:]
        try:
            parser.parse_args(argv)
        except SystemExit as exit_:
            pytest.fail(f"{command!r} does not parse (exit {exit_.code})")


def test_the_quickstart_is_linked_from_the_template_guide_and_the_readme() -> None:
    assert "tutorials/quickstart.md" in (DOCS / "how-to" / "template.md").read_text(encoding="utf-8")
    assert "docs/tutorials/quickstart.md" in (DOCS.parent / "README.md").read_text(encoding="utf-8")
