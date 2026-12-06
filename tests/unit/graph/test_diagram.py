"""The editable HTML diagram of the task graph: layers, a self-contained page and the edit guard."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

import pytest

from bricksmith.cli.main import main
from bricksmith.errors import EXIT_OK, EXIT_VALIDATION, ValidationError
from bricksmith.graph.diagram import SOURCE, diagram_data, is_untouched, layers, render_html, write_diagram
from bricksmith.graph.model import Edge, TaskGraph, TaskNode

if TYPE_CHECKING:
    from pathlib import Path


def node(name: str, *, schema: str = "s") -> TaskNode:
    return TaskNode(
        id=f"main.{schema}.{name}",
        catalog="main",
        schema=schema,
        name=name,
        kind="task",
        cls=name.title(),
        path=f"catalogs/main/{schema}/{name}.py",
        line=3,
        outputs=(f"main.{schema}.{name}",),
    )


def edge(consumer: str, producer: str | None, *, kind: str = "data", target: str | None = "") -> Edge:
    reference = producer.rsplit(".", 1)[-1] if producer else "nowhere"
    resolved = producer if target == "" else target
    return Edge(
        consumer=consumer,
        reference=reference,
        kind=kind,
        provenance="declared",
        target=resolved,
        producer=producer,
        path="catalogs/main/s/x.py",
        line=1,
    )


A, B, C, D, E = (f"main.s.{name}" for name in ("alpha", "bravo", "charlie", "delta", "echo"))


def synthetic() -> TaskGraph:
    """A chain, a fan-in, an ``after`` edge, a temporal self-read, an external read and an unresolved read."""
    tasks = tuple(node(name) for name in ("alpha", "bravo", "charlie", "delta", "echo"))
    edges = (
        edge(B, A),
        edge(C, B),
        edge(C, A),  # fan-in: charlie reads alpha and bravo
        edge(D, C, kind="after", target=None),
        edge(E, E, kind="temporal"),  # an earlier window of its own output: never constrains
        Edge(E, "vendor.public.rates", "external", "declared", "vendor.public.rates", None, "x.py", 2),
        Edge(A, "nowhere", "data", "inferred", None, None, "x.py", 4),
    )
    return TaskGraph(tasks=tasks, edges=edges)


def test_layers_follow_the_longest_chain_and_ignore_temporal_edges() -> None:
    assert layers(synthetic()) == {A: 0, B: 1, C: 2, D: 3, E: 0}


def test_a_cycle_is_still_drawable() -> None:
    graph = TaskGraph(tasks=(node("alpha"), node("bravo"), node("charlie")), edges=(edge(B, C), edge(C, B)))
    assert layers(graph) == {A: 0, B: 1, C: 1}


def test_unproduced_reads_become_source_nodes_in_the_first_column() -> None:
    data = diagram_data(synthetic())
    nodes = {item["id"]: item for item in data["nodes"]}  # type: ignore[union-attr]
    assert data["columns"] == 5
    assert {k: v["column"] for k, v in nodes.items()} == {
        f"{SOURCE}nowhere": 0,
        f"{SOURCE}vendor.public.rates": 0,
        A: 1,
        E: 1,
        B: 2,
        C: 3,
        D: 4,
    }
    assert nodes[f"{SOURCE}nowhere"]["kind"] == "unresolved"
    assert nodes[f"{SOURCE}vendor.public.rates"]["kind"] == "external"
    assert [(item["column"], item["row"]) for item in data["nodes"]] == [  # type: ignore[union-attr]
        (0, 0),
        (0, 1),
        (1, 0),
        (1, 1),
        (2, 0),
        (3, 0),
        (4, 0),
    ]
    assert len(data["edges"]) == len(synthetic().edges)  # type: ignore[arg-type]


def embedded(html: str) -> dict[str, object]:
    found = re.search(r'<script type="application/json" id="bricksmith-graph">(.*?)</script>', html, re.DOTALL)
    assert found is not None
    return json.loads(found.group(1))


def test_the_page_is_self_contained_and_carries_every_task_and_edge() -> None:
    graph = synthetic()
    html = render_html(graph)
    data = embedded(html)
    assert {item["id"] for item in data["nodes"]} >= {n.id for n in graph.tasks}  # type: ignore[union-attr]
    drawn = {(item["from"], item["to"], item["kind"]) for item in data["edges"]}  # type: ignore[union-attr]
    assert drawn == {
        (A, B, "data"),
        (B, C, "data"),
        (A, C, "data"),
        (C, D, "after"),
        (E, E, "temporal"),
        (f"{SOURCE}vendor.public.rates", E, "external"),
        (f"{SOURCE}nowhere", A, "data"),
    }
    assert "src=" not in html
    assert "<link" not in html
    assert "@import" not in html
    assert set(re.findall(r"https?://[^\s\"']+", html)) <= {"http://www.w3.org/2000/svg"}
    for action in ("save", "svg", "json", "reset"):
        assert f'data-action="{action}"' in html
    assert "pointerdown" in html
    assert "dblclick" in html


def test_rendering_is_deterministic_and_untouched() -> None:
    first, second = render_html(synthetic()), render_html(synthetic())
    assert first == second
    assert is_untouched(first)
    assert not is_untouched(first.replace('id="bricksmith-state">{}', 'id="bricksmith-state">{"notes":{}}'))
    assert not is_untouched("<html></html>")


def test_hostile_names_cannot_close_the_data_block() -> None:
    bad = TaskNode(
        id="main.s.x</script><script>alert(1)</script>",
        catalog="main",
        schema="s",
        name="x</script><script>alert(1)</script>",
        kind="task",
        cls="X",
        path="p.py",
        line=1,
    )
    html = render_html(TaskGraph(tasks=(bad,)))
    assert "alert(1)</script>" not in html
    assert embedded(html)["nodes"][0]["label"] == bad.name  # type: ignore[index]


def test_write_replaces_untouched_output_and_refuses_an_edited_file(tmp_path: Path) -> None:
    target = tmp_path / "out" / "graph.html"
    html = render_html(synthetic())
    write_diagram(target, html)
    write_diagram(target, html)  # untouched: replaced silently
    edited = html.replace('id="bricksmith-state">{}', 'id="bricksmith-state">{"notes":{"main.s.alpha":"hi"}}')
    target.write_text(edited, encoding="utf-8")
    with pytest.raises(ValidationError, match="--force"):
        write_diagram(target, html)
    assert target.read_text(encoding="utf-8") == edited
    write_diagram(target, html, force=True)
    assert target.read_text(encoding="utf-8") == html


def test_write_refuses_a_file_it_did_not_generate(tmp_path: Path) -> None:
    target = tmp_path / "notes.html"
    target.write_text("<p>mine</p>", encoding="utf-8")
    with pytest.raises(ValidationError):
        write_diagram(target, render_html(synthetic()))
    assert target.read_text(encoding="utf-8") == "<p>mine</p>"


def test_cli_writes_the_diagram_and_guards_edits(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = tmp_path / "catalogs/main/s/flow.py"
    source.parent.mkdir(parents=True)
    source.write_text(
        "from bricksmith.tasks import Task\n\n"
        "class First(Task):\n    pass\n\n"
        "class Second(Task):\n    reads = 'first'\n",
        encoding="utf-8",
    )
    out = tmp_path / "graph.html"
    args = ["tasks", "diagram", "--project", str(tmp_path), "--output", str(out)]
    assert main([*args, "--json"]) == EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload == {"edges": 1, "layers": 2, "path": str(out), "tasks": 2}
    assert {item["id"] for item in embedded(out.read_text(encoding="utf-8"))["nodes"]} == {  # type: ignore[union-attr]
        "main.s.first",
        "main.s.second",
    }
    assert main(args) == EXIT_OK
    assert capsys.readouterr().out.strip() == f"wrote {out}: 2 tasks, 1 edges, 2 columns"
    out.write_text(out.read_text(encoding="utf-8").replace("<title>", "<title>edited "), encoding="utf-8")
    assert main(args) == EXIT_VALIDATION
    assert "--force" in capsys.readouterr().err
    assert "edited" in out.read_text(encoding="utf-8")
    assert main([*args, "--force"]) == EXIT_OK
    assert is_untouched(out.read_text(encoding="utf-8"))
