"""Per-table connections and optional storage detail in the catalog report, on a synthetic project."""

# ruff: noqa: PT018 - dense assertions in synthetic tests

from __future__ import annotations

import json
import textwrap
from typing import TYPE_CHECKING

from bricksmith.catalogdocs import ExternalRead, SourceDoc, TableDetail, build_catalog, to_dict, to_json, to_markdown
from bricksmith.graph import load_graph

if TYPE_CHECKING:
    from pathlib import Path

FILES = {
    "catalogs/lake/raw/events.py": """
        from bricksmith.tasks import Task

        class Events(Task):
            def run(self, ctx):
                return ctx.read_external("vendor.feed.events")
    """,
    "catalogs/lake/core/sessions.py": """
        from bricksmith.tasks import Task

        class Sessions(Task):
            def run(self, ctx):
                ctx.read_state("sessions")
                ctx.read_external("vendor.feed.calendar")
                return ctx.read("lake.raw.events")
    """,
    "catalogs/lake/marts/daily.py": """
        from bricksmith.tasks import Task

        class Daily(Task):
            def run(self, ctx):
                return ctx.read("lake.core.sessions")
    """,
}


def project(root: Path) -> Path:
    for relative, text in FILES.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    (root / "bricksmith.toml").write_text("", encoding="utf-8")
    return root


def test_each_table_carries_sources_upstream_external_and_downstream(tmp_path: Path) -> None:
    report = build_catalog(load_graph(project(tmp_path)))
    tables = {t.name: t for t in report.tables}
    events, sessions, daily = tables["lake.raw.events"], tables["lake.core.sessions"], tables["lake.marts.daily"]
    assert events.sources == (SourceDoc("lake.raw.events", "catalogs/lake/raw/events.py", 4),)
    assert events.upstream == ()
    assert events.external == (ExternalRead("vendor.feed.events", "lake.raw.events"),)
    assert events.downstream == ("lake.core.sessions",)
    # A temporal self-read is neither upstream nor downstream of the table itself, only of others.
    assert sessions.upstream == ("lake.raw.events",)
    assert sessions.external == (ExternalRead("vendor.feed.calendar", "lake.core.sessions"),)
    assert sessions.downstream == ("lake.marts.daily",)
    assert daily.upstream == ("lake.core.sessions",) and daily.downstream == () and daily.external == ()


def test_connections_stay_out_of_the_published_json(tmp_path: Path) -> None:
    data = to_dict(build_catalog(load_graph(project(tmp_path))))
    keys = {key for table in data["tables"] for key in table}  # type: ignore[attr-defined]
    assert keys == {"columns", "description", "grain", "name", "physical", "producers", "scope", "status"}


def test_detail_appears_only_when_read(tmp_path: Path) -> None:
    graph = load_graph(project(tmp_path))
    plain = build_catalog(graph)
    assert "detail" not in to_json(plain) and "Table details" not in to_markdown(plain)
    physical = next(t.physical for t in plain.tables if t.name == "lake.core.sessions")
    detail = TableDetail(2048, 3, ("day",))
    report = build_catalog(graph, details={physical: detail})
    data = json.loads(to_json(report))
    described = [t for t in data["tables"] if "detail" in t]
    assert [t["name"] for t in described] == ["lake.core.sessions"]
    assert described[0]["detail"] == {"num_files": 3, "partition_columns": ["day"], "size_bytes": 2048}
    text = to_markdown(report)
    assert "## Table details" in text and "| lake.core.sessions | 2048 | 3 | day |" in text
    assert to_json(report) == to_json(build_catalog(graph, details={physical: detail}))
