"""Browsable catalog pages: page set, links, grouping, escaping, determinism and stale-page pruning."""

# ruff: noqa: PT018 - dense assertions in synthetic tests

from __future__ import annotations

import random
import textwrap
from dataclasses import replace
from typing import TYPE_CHECKING

from bricksmith.catalogdocs import TableDetail, build_catalog, to_pages, write_pages
from bricksmith.catalogdocs.pages import GROUP_LIMIT
from bricksmith.cli.main import main
from bricksmith.errors import EXIT_OK
from bricksmith.graph import load_graph
from bricksmith.registry import parse_registry

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

BASE = {
    "catalogs/lake/raw/clicks.py": """
        from bricksmith.tasks import Task

        class Clicks(Task):
            \"\"\"Raw clicks.\"\"\"

            def run(self, ctx):
                return ctx.read_external("vendor.feed.clicks")
    """,
    "catalogs/lake/core/visits.py": """
        from bricksmith.tasks import Task

        class Visits(Task):
            def run(self, ctx):
                return ctx.read("lake.raw.clicks")
    """,
}


def consumer(index: int, schema: str) -> tuple[str, str]:
    body = f"""
        from bricksmith.tasks import Task

        class Use{index}(Task):
            name = "use_{index}"

            def run(self, ctx):
                return ctx.read("lake.core.visits")
    """
    return f"catalogs/lake/{schema}/use_{index}.py", body


def project(root: Path, consumers: int = 2) -> Path:
    files = dict(BASE)
    files.update(consumer(i, "marts" if i % 2 else "apps") for i in range(consumers))
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    (root / "bricksmith.toml").write_text("", encoding="utf-8")
    return root


def test_page_set_is_index_schemas_and_tables(tmp_path: Path) -> None:
    pages = to_pages(build_catalog(load_graph(project(tmp_path))))
    assert sorted(pages) == [
        "index.md",
        "schemas/lake.apps.md",
        "schemas/lake.core.md",
        "schemas/lake.marts.md",
        "schemas/lake.raw.md",
        "tables/lake.apps.use_0.md",
        "tables/lake.core.visits.md",
        "tables/lake.marts.use_1.md",
        "tables/lake.raw.clicks.md",
    ]
    index = pages["index.md"]
    assert "[lake.core.visits](tables/lake.core.visits.md) | lake.core | 2 | 1 |" in index
    assert "| vendor.feed.clicks | lake.raw.clicks |" in index
    assert "[lake.raw](schemas/lake.raw.md) | 1 |" in index
    assert "Registry: not provided" in index
    schema = pages["schemas/lake.core.md"]
    assert "[lake.core.visits](../tables/lake.core.visits.md) | incomplete | 2 |" in schema


def test_table_page_lists_sources_upstream_external_and_downstream(tmp_path: Path) -> None:
    pages = to_pages(build_catalog(load_graph(project(tmp_path))), source_root="../project")
    visits = pages["tables/lake.core.visits.md"]
    assert visits.startswith("# lake.core.visits\n")
    assert "- Schema: [lake.core](../schemas/lake.core.md)" in visits
    assert "(../../project/catalogs/lake/core/visits.py#L4)" in visits
    assert "## Upstream\n\n- [lake.raw.clicks](../tables/lake.raw.clicks.md)" in visits
    assert "## External reads\n\n- none" in visits
    assert "## Downstream (2)" in visits
    assert "- [lake.apps.use\\_0](../tables/lake.apps.use_0.md)" in visits
    clicks = pages["tables/lake.raw.clicks.md"]
    assert "- vendor.feed.clicks (read by lake.raw.clicks)" in clicks
    assert "Catalog Explorer" not in clicks and "Size (bytes)" not in clicks


def test_many_consumers_are_grouped_by_scope(tmp_path: Path) -> None:
    many = GROUP_LIMIT + 2
    visits = to_pages(build_catalog(load_graph(project(tmp_path, many))))["tables/lake.core.visits.md"]
    assert f"## Downstream ({many})" in visits
    assert f"- lake.apps ({many // 2})\n  - [lake.apps.use\\_0]" in visits
    assert f"- lake.marts ({many // 2})\n" in visits
    few = to_pages(build_catalog(load_graph(project(tmp_path / "few", GROUP_LIMIT))))["tables/lake.core.visits.md"]
    downstream = few.split(f"## Downstream ({GROUP_LIMIT})\n\n", 1)[1].splitlines()
    assert len(downstream) == GROUP_LIMIT and all(line.startswith("- [lake.") for line in downstream)


def test_explorer_link_and_detail_only_when_given(tmp_path: Path) -> None:
    graph = load_graph(project(tmp_path))
    plain = build_catalog(graph)
    physical = next(t.physical for t in plain.tables if t.name == "lake.raw.clicks")
    report = build_catalog(graph, details={physical: TableDetail(10, 1, ())})
    clicks = to_pages(report, workspace_url="https://example.invalid/")["tables/lake.raw.clicks.md"]
    catalog, schema, table = physical.split(".")
    assert f"- Catalog Explorer: <https://example.invalid/explore/data/{catalog}/{schema}/{table}>" in clicks
    assert "- Size (bytes): 10\n- Files: 1\n- Partitioned by: none" in clicks


def test_cells_are_escaped(tmp_path: Path) -> None:
    graph = load_graph(project(tmp_path))
    report = build_catalog(graph)
    tables = tuple(replace(t, description="Rows | with *stars*") for t in report.tables)
    pages = to_pages(replace(report, tables=tables))
    assert "Rows \\| with \\*stars\\*" in pages["schemas/lake.core.md"]
    assert "Rows \\| with \\*stars\\*" in pages["tables/lake.core.visits.md"]


def test_shuffled_graph_gives_identical_pages(tmp_path: Path) -> None:
    graph = load_graph(project(tmp_path, GROUP_LIMIT + 3))
    expected = to_pages(build_catalog(graph))
    rng = random.Random(11)  # noqa: S311 - deterministic shuffle, not security
    for _ in range(4):
        parts = {name: list(getattr(graph, name)) for name in ("tasks", "outputs", "edges", "diagnostics")}
        for items in parts.values():
            rng.shuffle(items)
        assert to_pages(build_catalog(replace(graph, **{k: tuple(v) for k, v in parts.items()}))) == expected


def test_write_pages_prunes_only_stale_generated_pages(tmp_path: Path) -> None:
    out = tmp_path / "out"
    keep = [out / "README.md", out / "tables" / "notes.txt", out / "other" / "x.md"]
    for path in keep:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("mine", encoding="utf-8")
    stale = out / "tables" / "lake.gone.old.md"
    stale.write_text("old", encoding="utf-8")
    pages = to_pages(build_catalog(load_graph(project(tmp_path / "p"))))
    write_pages(out, pages)
    assert not stale.exists()
    assert all(path.read_text(encoding="utf-8") == "mine" for path in keep)
    assert {p.relative_to(out).as_posix() for p in out.rglob("*.md")} == {*pages, "README.md", "other/x.md"}
    first = {name: (out / name).read_bytes() for name in pages}
    write_pages(out, pages)
    assert {name: (out / name).read_bytes() for name in pages} == first
    assert all(b"\r\n" not in data for data in first.values())


def test_cli_writes_identical_pages_with_project_relative_source_links(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = project(tmp_path / "repo")
    out = tmp_path / "site" / "catalog"
    args = ["catalog", "render", "--project", str(root), "--pages", str(out), "--workspace-url", "https://w.invalid"]
    assert main(args) == EXIT_OK
    assert capsys.readouterr().out == ""
    first = {p.relative_to(out).as_posix(): p.read_bytes() for p in sorted(out.rglob("*.md"))}
    assert "index.md" in first and "tables/lake.core.visits.md" in first
    visits = first["tables/lake.core.visits.md"].decode()
    assert "(../../../repo/catalogs/lake/core/visits.py#L4)" in visits
    assert "<https://w.invalid/explore/data/" in visits
    assert main(args) == EXIT_OK
    assert {p.relative_to(out).as_posix(): p.read_bytes() for p in sorted(out.rglob("*.md"))} == first


def test_cli_refuses_pages_with_a_single_report_option(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = project(tmp_path / "repo")
    out = tmp_path / "pages"
    base = ["catalog", "render", "--project", str(root), "--pages", str(out)]
    for extra in (["--output", str(tmp_path / "c.md")], ["--format", "json"]):
        assert main([*base, *extra]) != EXIT_OK
        assert "--pages" in capsys.readouterr().err
    assert main(["--json", *base]) != EXIT_OK
    assert not out.exists()


POINTED = """
    from bricksmith.tasks import Task

    class Visits(Task):
        def run(self, ctx):
            clicks = ctx.read("lake.raw.clicks")
            return clicks.select("visit_id", "plain")
"""
COLUMNS = {
    "version": 1,
    "columns": [
        {"name": name, "type": "bigint", "sensitivity": "public"} for name in ("visit_id", "visit", "never_mentioned")
    ],
    "tables": {"lake.core.visits": {"columns": {"visit_id": {}, "visit": {}, "never_mentioned": {}}}},
}


def test_a_column_points_at_the_producer_line_naming_it_else_the_task_declaration(tmp_path: Path) -> None:
    root = project(tmp_path)
    (root / "catalogs/lake/core/visits.py").write_text(textwrap.dedent(POINTED), encoding="utf-8")
    report = build_catalog(load_graph(root), parse_registry(COLUMNS), project_root=root)
    visits = next(t for t in report.tables if t.name == "lake.core.visits")
    code = {c.name: (c.code.path, c.code.line) for c in visits.columns if c.code}
    path = "catalogs/lake/core/visits.py"
    assert code["visit_id"] == (path, 7)  # whole word: `visit` does not match inside `visit_id`
    assert code["visit"] == (path, 4)  # no whole-word line: the task declaration
    assert code["never_mentioned"] == (path, 4)
    page = to_pages(report, source_root="..")["tables/lake.core.visits.md"]
    assert "[catalogs/lake/core/visits.py:7](../../catalogs/lake/core/visits.py#L7)" in page
    assert "| Column | Type | Sensitivity | Description | Code |" in page


def test_without_a_project_root_no_pointer_is_read_or_rendered(tmp_path: Path) -> None:
    root = project(tmp_path)
    report = build_catalog(load_graph(root), parse_registry(COLUMNS))
    visits = next(t for t in report.tables if t.name == "lake.core.visits")
    assert all(c.code is None for c in visits.columns)
    assert "| - |" in to_pages(report)["tables/lake.core.visits.md"]


def test_a_table_without_a_readable_source_gets_no_pointer(tmp_path: Path) -> None:
    root = project(tmp_path)
    report = build_catalog(load_graph(root), parse_registry(COLUMNS), project_root=tmp_path / "elsewhere")
    visits = next(t for t in report.tables if t.name == "lake.core.visits")
    assert {c.name: (c.code.line if c.code else None) for c in visits.columns} == {
        "never_mentioned": 4,
        "visit": 4,
        "visit_id": 4,
    }
