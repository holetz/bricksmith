"""Analysis records: levels, minimums and cited tests checked against a temporary git history."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bricksmith.documents import parse_document
from bricksmith.documents.analysis import LEVELS, parse_test, record, render
from bricksmith.documents.citations import Git, check_documents
from tests.unit.documents.gitrepo import Repo

if TYPE_CHECKING:
    from pathlib import Path

TESTS = (
    "def test_ratio():\n    pass\n\n\ndef _helper():\n    pass\n\n\n"
    "class TestX:\n    async def test_nested(self):\n        pass\n\n    def test_inner():\n        pass\n"
)


@pytest.fixture
def analysis_repo(tmp_path: Path) -> Repo:
    repo = Repo(tmp_path / "repo")
    repo.write("tests/test_calc.py", TESTS)
    repo.write("src/calc.py", "def test_like():\n    pass\n")
    repo.commit()
    return repo


def _doc(analysis_repo: Repo, analysis: str) -> Path:
    text = f'+++\nversion = "1.0"\nstatus = "draft"\nowner = "team"\nsources = []\n\n[analysis]\n{analysis}+++\nBody.\n'
    return analysis_repo.write("docs/a.md", text)


def _codes(analysis_repo: Repo, analysis: str) -> list[tuple[str, str]]:
    path = _doc(analysis_repo, analysis)
    analysis_repo.commit()
    found = check_documents(Git(analysis_repo.root), [parse_document(path)])
    return [(f.code, f.subject) for f in found]


CITED = "tests/test_calc.py::test_ratio"
GOOD = f'type = "cohort"\nstate = "concluded"\nprovenance = ["table a"]\nlevel = 4\ntests = ["{CITED}"]\n'


def test_valid_level_four_record_passes(analysis_repo: Repo) -> None:
    assert _codes(analysis_repo, GOOD) == []


def test_nested_and_async_tests_are_found(analysis_repo: Repo) -> None:
    assert _codes(analysis_repo, GOOD.replace("test_ratio", "TestX::test_nested")) == []


def test_missing_cited_test_and_file_fail(analysis_repo: Repo) -> None:
    body = GOOD.replace(
        '["tests/test_calc.py::test_ratio"]', '["tests/test_calc.py::test_gone", "tests/no.py::t", "bad"]'
    )
    assert _codes(analysis_repo, body) == [
        ("test-missing", "tests/test_calc.py::test_gone"),
        ("test-missing-file", "tests/no.py::t"),
        ("test-citation-syntax", "bad"),
    ]


@pytest.mark.parametrize(
    ("cited", "code"),
    [
        ("tests/test_calc.py::NoSuchClass::test_nested", "test-missing"),
        ("tests/test_calc.py::TestX::test_ratio", "test-missing"),
        ("tests/test_calc.py::_helper", "test-not-a-test"),
        ("src/calc.py::test_like", "test-not-a-test"),
    ],
)
def test_citation_that_is_not_a_collected_test_fails(analysis_repo: Repo, cited: str, code: str) -> None:
    assert _codes(analysis_repo, GOOD.replace(CITED, cited)) == [(code, cited)]


def test_a_method_cited_through_its_class_passes(analysis_repo: Repo) -> None:
    assert _codes(analysis_repo, GOOD.replace("test_ratio", "TestX::test_inner")) == []


def test_a_test_removed_later_fails(analysis_repo: Repo) -> None:
    analysis_repo.write("tests/test_calc.py", "x = 1\n")
    assert [c for c, _ in _codes(analysis_repo, GOOD)] == ["test-missing"]


@pytest.mark.parametrize(
    ("analysis", "subject"),
    [
        ('type = "c"\nstate = "concluded"\nlevel = 2\n', "analysis.provenance"),
        ('type = "c"\nstate = "draft"\nprovenance = ["t"]\nlevel = 3\n', "analysis.state"),
        ('type = "c"\nstate = "concluded"\nprovenance = ["t"]\nlevel = 4\n', "analysis.tests"),
    ],
)
def test_level_minimums(analysis_repo: Repo, analysis: str, subject: str) -> None:
    assert _codes(analysis_repo, analysis) == [("analysis-minimum", subject)]


def test_invalid_fields(analysis_repo: Repo) -> None:
    codes = [c for c, _ in _codes(analysis_repo, 'state = "nope"\nlevel = 9\n')]
    assert codes == ["analysis-type", "analysis-state", "analysis-level"]


def test_document_without_a_record_is_unchanged(analysis_repo: Repo) -> None:
    path = analysis_repo.write(
        "docs/plain.md", '+++\nversion = "1.0"\nstatus = "draft"\nowner = "t"\nsources = []\n+++\nHi\n'
    )
    document = parse_document(path)
    assert record(document) is None
    assert render(document) == document.raw.decode()


def test_render_shows_level_and_what_it_allows(analysis_repo: Repo) -> None:
    out = render(parse_document(_doc(analysis_repo, GOOD)))
    assert "validation level: 4 (verified)" in out
    assert LEVELS[4][1] in out
    assert out.rstrip().endswith("Body.")


def test_parse_test() -> None:
    assert parse_test("a/b.py::c") == ("a/b.py", "c")
    assert parse_test("a/b.py::C::d") == ("a/b.py", "d")
    assert parse_test("a/b.py") is None
