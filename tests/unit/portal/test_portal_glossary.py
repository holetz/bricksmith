"""The Help glossary: ``docs/glossary.md`` read inside the project, with a size limit, as terms and definitions."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

from bricksmith.portal import glossary
from bricksmith.portal.panel import Partial, PortalContext
from bricksmith.portal.panels.help import PANEL as HELP
from bricksmith.portal.registry import Unavailable

if TYPE_CHECKING:
    from pathlib import Path

GLOSSARY = """---
type: glossary
---

# Glossary

* **Not a term** — this is above the Terms section.

## Terms

### G

* **Graft** — a shoot joined to a rootstock,
  so both grow as one.
- [Grain](how-to/registry.md) — the columns of one row, see [the guide](how-to/x.md) and [the site](https://example.test).
+ __Rootstock__: the plant that takes the graft.
* **Scion:** the shoot that is joined, <script>alert(1)</script>

```
* **Inside a fence** — not read.
```

<!-- * **Inside a comment** — not read. -->

## How to add

* **By hand** — not read either.
"""


def _write(project: Path, text: str) -> Path:
    path = project / glossary.PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _ctx(project: Path) -> PortalContext:
    return PortalContext(project, None)  # type: ignore[arg-type]


def test_the_terms_of_the_terms_section_are_read(tmp_path: Path) -> None:
    _write(tmp_path, GLOSSARY)
    found = HELP.glossary(_ctx(tmp_path), {})
    assert (found["present"], found["skipped"]) == (True, 0)
    assert [(e["term"], e["definition"]) for e in found["terms"]] == [
        ("Graft", "a shoot joined to a rootstock, so both grow as one."),
        ("Grain", "the columns of one row, see the guide and [the site](https://example.test)."),
        ("Rootstock", "the plant that takes the graft."),
        ("Scion", "the shoot that is joined, <script>alert(1)</script>"),
    ]


def test_an_entry_without_the_shape_is_counted_and_not_shown(tmp_path: Path) -> None:
    _write(tmp_path, "## Terms\n\n* **Bud** — a shoot not yet open.\n* Sap, the juice\n* **Bark**\n")
    assert glossary.read(tmp_path)["skipped"] == 2
    assert isinstance(HELP.glossary(_ctx(tmp_path), {}), Partial)
    _write(tmp_path, "## Terms\n\n| Term | Meaning |\n| --- | --- |\n| Bud | a shoot |\n| Sap | a juice |\n")
    assert glossary.read(tmp_path) == {"present": True, "terms": [], "skipped": 2}


def test_without_a_terms_heading_every_term_shaped_item_is_read(tmp_path: Path) -> None:
    _write(tmp_path, "# Words\n\n- **Bud** — a shoot not yet open.\n- an ordinary item\n- **Half** done\n")
    found = glossary.read(tmp_path)
    assert ([e["term"] for e in found["terms"]], found["skipped"]) == (["Bud"], 1)


def test_an_address_with_parentheses_leaves_nothing_behind(tmp_path: Path) -> None:
    _write(tmp_path, "* [Bud](notes/bud_(botany).md) — see [here](javascript:alert(1)) and [there](../a_(b).md).\n")
    assert glossary.read(tmp_path)["terms"] == [{"term": "Bud", "definition": "see here and there."}]


def test_numbered_and_set_in_lists_are_read_and_a_comment_mark_in_a_text_hides_nothing(tmp_path: Path) -> None:
    text = "## Terms ##\n\n  * **Bud** — opens with `<!--` in code.\n\n1. **Sap** — a juice. <!-- aside -->\n"
    _write(tmp_path, text + "2) Bark\n")
    found = glossary.read(tmp_path)
    assert [(e["term"], e["definition"]) for e in found["terms"]] == [
        ("Bud", "opens with `<!--` in code."),
        ("Sap", "a juice."),
    ]
    assert found["skipped"] == 1


@pytest.mark.parametrize(
    "items",
    [
        *(f"{' ' * n}* **Bud** — a.\n{' ' * n}* **Sap** — b.\n" for n in (1, 2, 3)),
        "  * **Bud** — a.\n\n  * **Sap** — b.\n",
        "  * **Bud** —\n    a.\n  * **Sap** — b.\n",
        "  1. **Bud** — a.\n  2. **Sap** — b.\n",
        "* **Bud** — a.\n * **Sap** — b.\n",
        "10. **Bud** — a.\n   11. **Sap** — b.\n",
    ],
    ids=["one space", "two", "three", "blank between", "continuation", "ordered", "after a flush one", "wide marker"],
)
def test_an_item_set_in_by_less_than_the_content_of_the_one_above_is_its_sibling(tmp_path: Path, items: str) -> None:
    _write(tmp_path, f"## Terms\n\n{items}")
    assert glossary.read(tmp_path) == {
        "present": True,
        "terms": [{"term": "Bud", "definition": "a."}, {"term": "Sap", "definition": "b."}],
        "skipped": 0,
    }


@pytest.mark.parametrize(
    "items",
    [
        "* **Bud** — a.\n  * **Sap** — b.\n",
        "  * **Bud** — a.\n\n    * **Sap** — b.\n",
        "* **Bud** — a.\n\t* **Sap** — b.\n",
    ],
    ids=["flush", "set in", "tab"],
)
def test_a_nested_item_stays_in_the_definition_above(tmp_path: Path, items: str) -> None:
    _write(tmp_path, f"## Terms\n\n{items}")
    found = glossary.read(tmp_path)
    assert (found["terms"], found["skipped"]) == ([{"term": "Bud", "definition": "a. **Sap** — b."}], 0)


def test_a_long_line_of_marks_is_read_at_once(tmp_path: Path) -> None:
    for mark in ("[", "<!--", " "):
        _write(tmp_path, "# " + mark * 25_000 + "x\n* **Bud** — " + mark * 25_000 + "x\n")
        assert [e["term"] for e in glossary.read(tmp_path)["terms"]] == ["Bud"]


def test_no_file_is_no_glossary(tmp_path: Path) -> None:
    assert glossary.read(tmp_path) == {"present": False, "terms": [], "skipped": 0}
    (tmp_path / "docs").write_text("a file where the folder would be")
    assert glossary.read(tmp_path)["present"] is False


def test_a_file_over_the_limit_is_refused_whole(tmp_path: Path) -> None:
    line = "* **Bud** — a shoot.\n"
    _write(tmp_path, line * (glossary.MAX_BYTES // len(line.encode()) + 1))
    with pytest.raises(Unavailable, match=r"^docs/glossary\.md is larger than 256 KB$"):
        HELP.glossary(_ctx(tmp_path), {})


@pytest.mark.parametrize("kind", ["outside", "dangling", "loop", "folder", "pipe", "bytes"])
def test_what_is_not_a_readable_file_of_the_project_is_refused_without_naming_it(tmp_path: Path, kind: str) -> None:
    project = tmp_path / "project"
    (project / "docs").mkdir(parents=True)
    path = project / glossary.PATH
    secret = tmp_path / "token=invented-s3cret.md"
    if kind == "outside":
        secret.write_text("* **Bud** — a shoot.\n")
        path.symlink_to(secret)
    elif kind == "dangling":
        path.symlink_to(secret)
    elif kind == "loop":
        path.symlink_to(path)
    elif kind == "folder":
        path.mkdir()
    elif kind == "pipe":
        os.mkfifo(path)
    else:
        path.write_bytes(b"\xff\xfe\x00bad")
    with pytest.raises(glossary.Unreadable) as refused:
        glossary.read(project)
    assert str(refused.value).startswith("docs/glossary.md ")
    assert "s3cret" not in str(refused.value)


def test_a_linked_docs_folder_outside_the_project_is_refused(tmp_path: Path) -> None:
    project, elsewhere = tmp_path / "project", tmp_path / "elsewhere"
    project.mkdir()
    elsewhere.mkdir()
    (elsewhere / "glossary.md").write_text("* **Bud** — a shoot.\n")
    (project / "docs").symlink_to(elsewhere)
    with pytest.raises(glossary.Unreadable, match="points outside the project"):
        glossary.read(project)
