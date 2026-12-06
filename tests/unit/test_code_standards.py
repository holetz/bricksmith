"""The code standards pages exist, parse and are wired into the review context."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.docs

ROOT = Path(__file__).resolve().parents[2]
CODE_STANDARDS = ROOT / "docs" / "standards" / "code"
PAGES = (
    "spark-performance.md",
    "conventions.md",
    "ai-coding.md",
    "validation.md",
    "delta-pitfalls.md",
)
SPARK_RULES = (
    "Filter and project before joining",
    "Keep data off the driver",
    "Do not count between steps",
    "Materialize once before several MERGEs",
    "Lay out tables for the readers' filters",
)
PYTHON_BLOCK = re.compile(r"```python\n(.*?)```", re.DOTALL)


def _frontmatter(text: str) -> str:
    assert text.startswith("---\n"), "page must open with frontmatter"
    return text.split("---\n", 2)[1]


def _sections(text: str) -> dict[str, str]:
    parts = re.split(r"^### (.+)$", text, flags=re.MULTILINE)
    return {parts[i].strip(): parts[i + 1] for i in range(1, len(parts), 2)}


@pytest.mark.parametrize("page", PAGES)
def test_page_is_a_standard(page: str) -> None:
    text = (CODE_STANDARDS / page).read_text(encoding="utf-8")
    frontmatter = _frontmatter(text)
    assert "type: standard" in frontmatter
    assert re.search(r"^resource: .+$", frontmatter, flags=re.MULTILINE)
    assert re.search(r"^description: .+$", frontmatter, flags=re.MULTILINE)


@pytest.mark.parametrize("rule", SPARK_RULES)
def test_spark_rule_has_parsing_before_and_after(rule: str) -> None:
    sections = _sections((CODE_STANDARDS / "spark-performance.md").read_text(encoding="utf-8"))
    assert rule in sections, f"missing rule section: {rule}"
    blocks = PYTHON_BLOCK.findall(sections[rule])
    openers = {block.splitlines()[0].strip() for block in blocks if block.strip()}
    assert {"# before", "# after"} <= openers
    for block in blocks:
        ast.parse(block)


def test_delta_pitfalls_cover_each_hazard() -> None:
    text = (CODE_STANDARDS / "delta-pitfalls.md").read_text(encoding="utf-8").lower()
    for hazard in ("deep clone", "row filter", "time travel", "column mapping"):
        assert hazard in text, f"missing pitfall: {hazard}"


def test_review_context_links_every_page() -> None:
    review = (ROOT / "REVIEW.md").read_text(encoding="utf-8")
    for page in PAGES:
        assert f"docs/standards/code/{page}" in review, f"REVIEW.md does not link {page}"


def test_standards_index_lists_the_code_subtopic() -> None:
    index = (ROOT / "docs" / "standards" / "index.md").read_text(encoding="utf-8")
    assert "(code/index.md)" in index
