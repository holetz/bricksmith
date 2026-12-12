"""The digests: one page per month, an index, grouping by stage then category, and determinism."""

from __future__ import annotations

from typing import TYPE_CHECKING

from bricksmith.platformkb.model import Record, record_id
from bricksmith.platformkb.render import render

if TYPE_CHECKING:
    from pathlib import Path


def make(guid: str, published: str, title: str, stage: str, categories: tuple[str, ...], **extra: str) -> Record:
    return Record(
        record_id("docs", guid), "docs", title, f"https://x.example/{guid}", published, categories, stage,
        extra.get("runtime"), "", "2026-12-09",
    )  # fmt: skip


RECORDS = [
    make("a", "2026-12-08", "Attributed cost (Beta)", "beta", ("Product", "System tables")),
    make("b", "2026-12-07", "Runtime 19.0 is generally available", "ga", ("Databricks Runtime",), runtime="19.0"),
    make("c", "2026-12-02", "Genie [agents] (Public Preview)", "public-preview", ("Genie",)),
    make("d", "2026-11-20", "A note", "unspecified", ()),
]


def test_one_digest_per_month_and_an_index(tmp_path: Path) -> None:
    written = render(RECORDS, tmp_path)
    assert [p.relative_to(tmp_path).as_posix() for p in written] == [
        "digest/2026-11.md",
        "digest/2026-12.md",
        "digest/index.md",
        "index.md",
    ]
    december = (tmp_path / "digest/2026-12.md").read_text(encoding="utf-8")
    assert december.index("## Generally available") < december.index("## Public preview") < december.index("## Beta")
    assert "* [Attributed cost (Beta)](https://x.example/a) — 2026-12-08" in december
    assert "(runtime 19.0)" in december
    assert "Genie \\[agents\\]" in december
    assert "### Uncategorized" in (tmp_path / "digest/2026-11.md").read_text(encoding="utf-8")
    index = (tmp_path / "index.md").read_text(encoding="utf-8")
    assert "4 records in 2 months" in index
    assert "(digest/index.md)" in index
    pages = (tmp_path / "digest/index.md").read_text(encoding="utf-8")
    assert pages.index("(2026-12.md)") < pages.index("(2026-11.md)")


def test_rendering_twice_writes_the_same_bytes(tmp_path: Path) -> None:
    render(RECORDS, tmp_path)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*.md")}
    render(list(reversed(RECORDS)), tmp_path)
    assert {p: p.read_bytes() for p in tmp_path.rglob("*.md")} == before


def test_frontmatter_is_added_to_digests_only_on_request(tmp_path: Path) -> None:
    render(RECORDS, tmp_path / "plain")
    render(RECORDS, tmp_path / "bundle", frontmatter=True)
    assert not (tmp_path / "plain/digest/2026-12.md").read_text(encoding="utf-8").startswith("---")
    page = (tmp_path / "bundle/digest/2026-12.md").read_text(encoding="utf-8")
    assert page.startswith('---\ntype: project\ntitle: "Platform changes of 2026-12"\n')
    assert 'timestamp: "2026-12-09T00:00:00+00:00"' in page
    assert not (tmp_path / "bundle/index.md").read_text(encoding="utf-8").startswith("---")


def test_an_empty_store_renders_an_index_only(tmp_path: Path) -> None:
    written = render([], tmp_path)
    assert [p.name for p in written] == ["index.md"]
    assert "0 records in 0 months" in (tmp_path / "index.md").read_text(encoding="utf-8")
