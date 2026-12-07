"""Catalog report: independent expectations, determinism, incomplete metadata and offline behavior."""

# ruff: noqa: PT018 - dense assertions in synthetic tests

from __future__ import annotations

import json
import random
import subprocess
import sys
import textwrap
from dataclasses import replace
from typing import TYPE_CHECKING

from bricksmith.catalogdocs import TableDetail, build_catalog, to_dict, to_json, to_markdown
from bricksmith.cli.main import build_parser, main
from bricksmith.errors import EXIT_CONFIG, EXIT_OK
from bricksmith.graph import load_graph
from bricksmith.registry import parse_registry

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

    from bricksmith.registry import Registry

FILES = {
    "catalogs/main/sales/orders.py": """
        import pyspark  # heavy: must never be imported
        from bricksmith.tasks import Task

        raise RuntimeError("task modules must not be executed")

        class Orders(Task):
            def run(self, ctx):
                return None
    """,
    "catalogs/main/sales/features.py": """
        from bricksmith.tasks import Task

        class Features(Task):
            def run(self, ctx):
                return ctx.read("orders")
    """,
    "catalogs/main/sales/churn.py": """
        from bricksmith.tasks import Predict, Train

        class ChurnTrain(Train):
            name = "train"
            outputs = "churn_runs"
            model = "churn_v1"
            spec = "models/churn_v1.toml"
            secret = "do-not-dump"

            def run(self, ctx):
                return ctx.read("features")

        class ChurnPredict(Predict):
            name = "predict"
            outputs = "churn_scores"
            model = "churn_v1"
            spec = "models/churn_v1.toml"
            alias = "champion"

            def run(self, ctx):
                return ctx.read("features")
    """,
}

REGISTRY = {
    "version": 1,
    "columns": [
        {"name": "id", "type": "bigint", "description": "Key | with `pipe`", "sensitivity": "public"},
        {"name": "email", "type": "string", "description": "Mail", "sensitivity": "unclassified"},
    ],
    "tables": {
        "main.sales.orders": {
            "description": "Orders *table*",
            "grain": ["id"],
            "columns": {"id": {}, "email": {}, "ghost": {}},
        },
        "main.sales.orphan": {"columns": {"id": {}}},
    },
}


def project(root: Path) -> Path:
    for relative, text in FILES.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    (root / "bricksmith.toml").write_text("", encoding="utf-8")
    return root


def registry() -> Registry:
    return parse_registry(REGISTRY)


def test_expected_lineage_models_and_coverage(tmp_path: Path) -> None:
    graph = load_graph(project(tmp_path))
    report = to_dict(build_catalog(graph, registry()))  # type: ignore[arg-type]
    assert [t["name"] for t in report["tables"]] == [  # type: ignore[index]
        "main.sales.churn_runs",
        "main.sales.churn_scores",
        "main.sales.features",
        "main.sales.orders",
    ]
    lineage = {(x["consumer"], x["producer"]) for x in report["lineage"]}  # type: ignore[attr-defined]
    assert lineage == {
        ("main.sales.features", "main.sales.orders"),
        ("main.sales.train", "main.sales.features"),
        ("main.sales.predict", "main.sales.features"),
    }
    assert report["models"] == [  # type: ignore[comparison-overlap]
        {
            "name": "churn_v1",
            "tasks": [
                {"alias": "", "id": "main.sales.train", "role": "train"},
                {"alias": "champion", "id": "main.sales.predict", "role": "predict"},
            ][::-1],
        }
    ]
    assert report["coverage"] == {  # type: ignore[comparison-overlap]
        "classified": ["main.sales.orders.id"],
        "unclassified": ["main.sales.orders.email"],
        "unknown": ["main.sales.orders.ghost"],
    }
    assert report["registry_only"] == ["main.sales.orphan"]
    assert report["incomplete"] == ["main.sales.churn_runs", "main.sales.churn_scores", "main.sales.features"]
    orders = next(t for t in report["tables"] if t["name"] == "main.sales.orders")  # type: ignore[attr-defined]
    assert orders["grain"] == ["id"]
    assert "do-not-dump" not in json.dumps(report)


def test_shuffled_input_is_stable(tmp_path: Path) -> None:
    graph = load_graph(project(tmp_path))
    expected = to_json(build_catalog(graph, registry()))  # type: ignore[arg-type]
    expected_md = to_markdown(build_catalog(graph, registry()))  # type: ignore[arg-type]
    rng = random.Random(7)  # noqa: S311 - deterministic shuffle, not security
    for _ in range(5):
        parts = {name: list(getattr(graph, name)) for name in ("tasks", "outputs", "edges", "diagnostics")}
        for items in parts.values():
            rng.shuffle(items)
        shuffled = replace(graph, **{k: tuple(v) for k, v in parts.items()})
        report = build_catalog(shuffled, registry())  # type: ignore[arg-type]
        assert to_json(report) == expected
        assert to_markdown(report) == expected_md


def test_missing_registry_is_visibly_incomplete(tmp_path: Path) -> None:
    report = build_catalog(load_graph(project(tmp_path)))
    assert not report.registry_loaded
    assert len(report.incomplete) == 4
    assert "column metadata is incomplete" in to_markdown(report)
    assert report.classified == report.unclassified == report.unknown == ()


def test_markdown_escapes_cells(tmp_path: Path) -> None:
    text = to_markdown(build_catalog(load_graph(project(tmp_path)), registry()))  # type: ignore[arg-type]
    assert "Key \\| with \\`pipe\\`" in text
    assert "Orders \\*table\\*" in text


def test_cli_stdout_file_and_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = project(tmp_path / "p")
    reg = tmp_path / "registry.toml"
    reg.write_text(
        'version = 1\n[[columns]]\nname = "id"\ntype = "bigint"\nsensitivity = "public"\n'
        '[tables."main.sales.orders".columns.id]\n',
        encoding="utf-8",
    )
    base = ["--env", "free", "--env-file", str(tmp_path / "none.env")]
    (tmp_path / "none.env").write_text("", encoding="utf-8")
    assert main([*base, "catalog", "render", "--project", str(root), "--registry", str(reg), "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["registry_loaded"] is True
    out = tmp_path / "catalog.md"
    assert main([*base, "catalog", "render", "--project", str(root), "--output", str(out)]) == EXIT_OK
    assert capsys.readouterr().out == ""
    assert out.read_text(encoding="utf-8").startswith("# Catalog")
    bad = main([*base, "catalog", "render", "--project", str(root), "--registry", str(tmp_path / "missing.toml")])
    assert bad != EXIT_OK
    assert "cannot read registry" in capsys.readouterr().err
    blocked = main([*base, "catalog", "render", "--project", str(root), "--output", str(tmp_path)])
    assert blocked != EXIT_OK
    assert "cannot write" in capsys.readouterr().err
    assert EXIT_CONFIG != EXIT_OK


def test_render_never_executes_or_imports_heavy_modules(tmp_path: Path) -> None:
    root = project(tmp_path)
    script = (
        "import sys\n"
        "from bricksmith.catalogdocs import build_catalog, to_json\n"
        "from bricksmith.graph import load_graph\n"
        "to_json(build_catalog(load_graph(sys.argv[1])))\n"
        "print(sorted(m for m in sys.modules if m.split('.')[0] in ('pyspark', 'mlflow', 'databricks')))\n"
    )
    done = subprocess.run([sys.executable, "-c", script, str(root)], capture_output=True, text=True, check=True)
    assert done.stdout.strip() == "[]"


EXEMPTION_TOML = '[[exemptions]]\nrule = "cycle"\nsubject = "x"\nreason = "r"\nexpires = {expires}\n'


def test_catalog_output_does_not_depend_on_exemption_expiry(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = project(tmp_path)
    base = ["--env", "free", "--env-file", str(tmp_path / "none.env")]
    (tmp_path / "none.env").write_text("", encoding="utf-8")
    for expires in ("2020-01-01", "2099-01-01"):
        (root / "bricksmith.toml").write_text(EXEMPTION_TOML.format(expires=expires), encoding="utf-8")
        assert main([*base, "catalog", "render", "--project", str(root), "--format", "json"]) == 0
        text = capsys.readouterr().out
        assert "unused_exemption" in text
        assert "expired_exemption" not in text


def test_missing_project_file_fails_without_output(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = ["--env", "free", "--env-file", str(tmp_path / "none.env")]
    (tmp_path / "none.env").write_text("", encoding="utf-8")
    bare = tmp_path / "bare"
    bare.mkdir()
    out = tmp_path / "catalog.json"
    for target in (tmp_path / "does-not-exist", bare):
        args = [*base, "catalog", "render", "--project", str(target), "--format", "json", "--output", str(out)]
        assert main(args) == EXIT_CONFIG
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "bricksmith.toml" in captured.err
        assert not out.exists()


def test_last_write_provenance_is_shown_only_when_given(tmp_path: Path) -> None:
    from bricksmith.storage import WriteProvenance  # noqa: PLC0415

    graph = load_graph(project(tmp_path))
    plain = build_catalog(graph, registry())  # type: ignore[arg-type]
    assert "last_write" not in to_json(plain) and "Last writes" not in to_markdown(plain)
    stamp = WriteProvenance("main.sales.orders", "run-1", "plan-abc", "rev123")
    physical = next(t.physical for t in plain.tables if t.name == "main.sales.orders")
    report = build_catalog(graph, registry(), {physical: stamp})  # type: ignore[arg-type]
    data = to_dict(report)
    orders = next(t for t in data["tables"] if t["name"] == "main.sales.orders")  # type: ignore[attr-defined]
    assert orders["last_write"] == stamp.to_dict()
    assert sum("last_write" in t for t in data["tables"]) == 1  # type: ignore[attr-defined]
    text = to_markdown(report)
    assert "## Last writes" in text and "run-1" in text and "rev123" in text
    assert to_json(report) == to_json(build_catalog(graph, registry(), {physical: stamp}))  # type: ignore[arg-type]


def _fake_context(monkeypatch: pytest.MonkeyPatch) -> None:
    """Patch the CLI context resolver once every command group is imported.

    Group modules bind ``context_from_args`` at import time, so a group first imported while the patch is active would
    keep the fake after the test and break later tests that run the real resolver.
    """
    build_parser()
    monkeypatch.setattr("bricksmith.cli.common.context_from_args", lambda _args: object())


def test_live_flag_reads_provenance_through_the_selected_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from bricksmith.storage import WriteProvenance  # noqa: PLC0415

    seen: list[list[str]] = []

    def fake_read_all(_spark: object, targets: list[str]) -> dict[str, WriteProvenance]:
        seen.append(list(targets))
        return {targets[0]: WriteProvenance("t", "run-9", "p", "r")}

    class FakeClients:
        def __init__(self, _context: object) -> None: ...

        def spark(self) -> object:
            return object()

    monkeypatch.setattr("bricksmith.storage.provenance.read_all", fake_read_all)
    monkeypatch.setattr("bricksmith.clients.Clients", FakeClients)
    _fake_context(monkeypatch)
    root = project(tmp_path)
    assert main(["catalog", "render", "--project", str(root), "--format", "json", "--live"]) == EXIT_OK
    assert '"run-9"' in capsys.readouterr().out and len(seen) == 1
    assert main(["catalog", "render", "--project", str(root), "--format", "json"]) == EXIT_OK
    assert len(seen) == 1 and "run-9" not in capsys.readouterr().out


class FakeSpark:
    """Answers DESCRIBE statements from a dict of physical name to detail row; anything else is recorded and fails."""

    def __init__(self, details: dict[str, dict[str, object]]) -> None:
        self.details = details
        self.statements: list[str] = []

    def sql(self, statement: str) -> object:
        self.statements.append(statement)
        name = statement.rsplit(" ", 1)[-1].replace("`", "")
        if statement.startswith("DESCRIBE HISTORY"):
            rows: list[dict[str, object]] = []
        elif statement.startswith("DESCRIBE DETAIL") and name in self.details:
            rows = [self.details[name]]
        else:
            raise RuntimeError(statement)

        class Result:
            def collect(self) -> list[dict[str, object]]:
                return rows

        return Result()


def test_live_flag_reads_detail_from_metadata_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = project(tmp_path)
    physical = next(o.physical for o in load_graph(root).outputs if o.name == "main.sales.orders")
    spark = FakeSpark({physical: {"sizeInBytes": 4096, "numFiles": 2, "partitionColumns": ["day"]}})

    class FakeClients:
        def __init__(self, _context: object) -> None: ...

        def spark(self) -> object:
            return spark

    monkeypatch.setattr("bricksmith.clients.Clients", FakeClients)
    _fake_context(monkeypatch)
    assert main(["catalog", "render", "--project", str(root), "--format", "json", "--live"]) == EXIT_OK
    data = json.loads(capsys.readouterr().out)
    described = {t["name"]: t["detail"] for t in data["tables"] if "detail" in t}
    assert described == {"main.sales.orders": {"num_files": 2, "partition_columns": ["day"], "size_bytes": 4096}}
    details = [s for s in spark.statements if s.startswith("DESCRIBE DETAIL")]
    assert len(details) == len(data["tables"])
    assert all(s.startswith(("DESCRIBE DETAIL ", "DESCRIBE HISTORY ")) for s in spark.statements)


def test_detail_reader_leaves_out_what_it_cannot_describe() -> None:
    from bricksmith.catalogdocs.live import read_details  # noqa: PLC0415

    spark = FakeSpark({"c.s.ok": {"sizeInBytes": 1, "numFiles": 1, "partitionColumns": []}, "c.s.odd": {}})
    assert read_details(spark, ["c.s.ok", "c.s.odd", "c.s.missing"]) == {"c.s.ok": TableDetail(1, 1, ())}


def test_revision_is_stamped_only_when_given(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = project(tmp_path / "p")
    plain = ["catalog", "render", "--project", str(root)]
    assert main([*plain, "--format", "json"]) == EXIT_OK
    assert "revision" not in json.loads(capsys.readouterr().out)
    assert main([*plain, "--format", "json", "--revision", "abc123"]) == EXIT_OK
    assert json.loads(capsys.readouterr().out)["revision"] == "abc123"
    assert main([*plain, "--revision", "abc123"]) == EXIT_OK
    assert capsys.readouterr().out.startswith("# Catalog\n\nRevision: abc123\n")
    pages = tmp_path / "pages"
    assert main([*plain, "--pages", str(pages), "--revision", "abc123"]) == EXIT_OK
    assert "Revision: abc123" in (pages / "index.md").read_text(encoding="utf-8")


def test_json_columns_carry_a_code_pointer_when_the_project_root_is_given(tmp_path: Path) -> None:
    root = project(tmp_path)
    report = build_catalog(load_graph(root), registry(), project_root=root)
    columns = [c for t in to_dict(report)["tables"] for c in t["columns"]]  # type: ignore[index, union-attr]
    assert columns
    assert all(c["code"]["path"].endswith(".py") and c["code"]["line"] >= 1 for c in columns)
