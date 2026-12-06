"""Front matter parsing and validation of versioned documents (synthetic files only)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.documents import Citation, discover, parse_document

if TYPE_CHECKING:
    from pathlib import Path

SHA = "a" * 40


def _doc(tmp_path: Path, head: str, body: str = "Body.\n", name: str = "guide.md") -> Path:
    path = tmp_path / name
    path.write_text(f"+++\n{head}+++\n{body}", encoding="utf-8")
    return path


def _codes(path: Path) -> list[str]:
    return [f.code for f in parse_document(path).findings]


VALID = f'version = "1.2"\nstatus = "issued"\nowner = "data-team"\nsources = ["src/a.py@{SHA[:7]}:3-9"]\n'


def test_valid_front_matter_has_no_finding(tmp_path: Path) -> None:
    document = parse_document(_doc(tmp_path, VALID))
    assert document.findings == ()
    assert (document.version, document.status, document.owner, document.id) == ("1.2", "issued", "data-team", "guide")
    assert document.citations == (Citation("src/a.py", "aaaaaaa", 3, 9),)


@pytest.mark.parametrize(
    ("head", "code"),
    [
        ('status = "draft"\nowner = "o"\nsources = []\n', "version"),
        ('version = "v1"\nstatus = "draft"\nowner = "o"\nsources = []\n', "version"),
        ('version = 1.0\nstatus = "draft"\nowner = "o"\nsources = []\n', "version"),
        ('version = "1.0"\nstatus = "final"\nowner = "o"\nsources = []\n', "status"),
        ('version = "1.0"\nstatus = "draft"\nowner = " "\nsources = []\n', "owner"),
        ('version = "1.0"\nstatus = "draft"\nowner = "o"\nsources = "x"\n', "sources"),
        ('version = "1.0"\nstatus = "draft"\nowner = "o"\n', "sources"),
        ('version = "1.0"\nstatus = "issued"\nowner = "o"\nsources = []\n', "sources"),
        ('version = "1.0"\nstatus = "draft"\nowner = "o"\nsources = ["src/a.py"]\n', "citation-syntax"),
        ('version = "1.0"\nstatus = "draft"\nowner = "o"\nsources = [3]\n', "citation-syntax"),
        (f'version = "1.0"\nstatus = "draft"\nowner = "o"\nsources = ["a.py@{SHA}:9-2"]\n', "line-range"),
        ('version = "1.0"\nstatus = "draft"\nowner = "o"\nsources = []\nid = "../x"\n', "id"),
    ],
)
def test_each_bad_field_is_one_finding(tmp_path: Path, head: str, code: str) -> None:
    findings = parse_document(_doc(tmp_path, head)).findings
    assert [f.code for f in findings] == [code]
    assert findings[0].document.endswith("guide.md")


def test_a_draft_may_have_no_sources(tmp_path: Path) -> None:
    assert _codes(_doc(tmp_path, 'version = "0.1"\nstatus = "draft"\nowner = "o"\nsources = []\n')) == []


def test_missing_and_invalid_front_matter(tmp_path: Path) -> None:
    plain = tmp_path / "plain.md"
    plain.write_text("# No front matter\n", encoding="utf-8")
    unterminated = tmp_path / "open.md"
    unterminated.write_text('+++\nversion = "1.0"\n', encoding="utf-8")
    broken = _doc(tmp_path, "version = \n", name="broken.md")
    assert _codes(plain) == ["front-matter"]
    assert _codes(unterminated) == ["front-matter"]
    assert _codes(broken) == ["front-matter"]


def test_inline_citations_in_backticks_are_collected_once(tmp_path: Path) -> None:
    body = f"See `src/b.py@{SHA}:4` and again `src/a.py@{SHA[:7]}:3-9`; plain src/c.py@{SHA}:1 is prose.\n"
    document = parse_document(_doc(tmp_path, VALID, body))
    assert [str(c) for c in document.citations] == ["src/a.py@aaaaaaa:3-9", f"src/b.py@{SHA}:4"]


def test_explicit_id_names_the_document(tmp_path: Path) -> None:
    assert parse_document(_doc(tmp_path, VALID + 'id = "runbook.v"\n')).id == "runbook.v"


def test_discover_expands_directories_and_reports_missing_paths(tmp_path: Path) -> None:
    docs = tmp_path / "docs"
    (docs / "nested").mkdir(parents=True)
    first = _doc(docs, VALID, name="one.md")
    second = _doc(docs / "nested", VALID, name="two.md")
    (docs / "readme.md").write_text("# not versioned\n", encoding="utf-8")
    (docs / "notes.txt").write_text("+++\n", encoding="utf-8")
    plain = docs / "readme.md"
    found, findings = discover([docs, plain, tmp_path / "absent.md"])
    assert found == [second, first, plain]
    assert [(f.code, f.document.endswith("absent.md")) for f in findings] == [("missing", True)]
